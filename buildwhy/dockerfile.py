"""Conservative, non-executing model of the standard Dockerfile frontend.

Digests identify changes in modeled source, not BuildKit LLB/cache keys. Only
stage IDs, ordinary local source/exclusion patterns, and argument *names* may
leave the parser in cleartext. Unsupported syntax never becomes a guessed path.
See https://docs.docker.com/reference/dockerfile/ for the actual language.
"""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shlex

_OPS = frozenset("""ADD ARG CMD COPY ENTRYPOINT ENV EXPOSE FROM HEALTHCHECK LABEL
MAINTAINER ONBUILD RUN SHELL STOPSIGNAL USER VOLUME WORKDIR""".split())
_IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,127}\Z", re.ASCII)
_STAGE = re.compile(r"[a-z][a-z0-9_.-]{0,127}\Z", re.ASCII)
_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z_0-9]*)", re.ASCII)
_DIRECTIVE = re.compile(r"^\s*#\s*(syntax|escape|check)\s*=\s*(.*?)\s*$", re.I)
_FRONTEND = re.compile(r"(?:(?:docker\.io|registry-1\.docker\.io)/)?docker/dockerfile(?=[:@]|$)", re.I)
_REMOTE = re.compile(r"^(?:[a-z][a-z0-9+.\-]*:|[^/\s]+@[^/\s:]+:|//)", re.I)
# Quoted words and escapes are kept intact here (in particular for heredocs).
_WORD = re.compile(r"""(?:[^\s'"\\]|\\.|'(?:[^']*)'|"(?:[^"\\]|\\.)*")+""")
_REFDOC = re.compile(r"[0-9]*<<(-?)([^<]+)\Z", re.DOTALL)


def _digest(*parts: object) -> str:
    data = json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(data).hexdigest()


def _words(raw: str) -> list[str]:
    words = []
    off = 0
    for m in _WORD.finditer(raw):
        if raw[off:m.start()].strip():
            raise ValueError("unsupported quoted word")
        words.append(m.group())
        off = m.end()
    if raw[off:].strip():
        raise ValueError("unsupported quoted word")
    return words


def _unquote(raw: str) -> str:
    try:
        words = shlex.split(raw, comments=False, posix=True)
    except ValueError:
        raise ValueError("unsupported quoted word") from None
    if len(words) != 1:
        raise ValueError("unsupported quoted word")
    return words[0]


def _flags(arg: str) -> tuple[list[tuple[str, str | None]], str]:
    """Read leading --opt[=v] tokens without interpreting the command/data."""
    out = []
    pos = 0
    while arg.startswith("--", pos):
        m = _WORD.match(arg, pos)
        if not m or (m.end() < len(arg) and not arg[m.end()].isspace()):
            raise ValueError("unsupported flag syntax")
        token = _unquote(m.group())[2:]
        key, eq, value = token.partition("=")
        pos = m.end()
        while pos < len(arg) and arg[pos].isspace():
            pos += 1
        if not token:  # literal flag terminator
            break
        out.append((key.lower(), value if eq else None))
    return out, arg[pos:]


def _refs(raw: str) -> set[str]:
    return {name for name in _REF.findall(raw) if _IDENT.fullmatch(name)}


_EXPANDING = frozenset("ADD COPY ENV EXPOSE LABEL USER VOLUME WORKDIR STOPSIGNAL".split())


def _lex_refs(raw: str, escape: str) -> set[str]:
    """Recognize common Dockerfile $NAME/${NAME...} syntax, not runtime shell use."""
    found, quoted, i = set(), None, 0
    while i < len(raw):
        c = raw[i]
        if quoted != "'" and c == escape:
            i += 2
            continue
        if c in "'\"" and (quoted is None or quoted == c):
            quoted = None if quoted else c
        elif c == "$" and quoted != "'":
            m = _REF.match(raw, i)
            if m and _IDENT.fullmatch(m[1]):
                found.add(m[1])
                i = m.end()
                continue
        i += 1
    return found


def _expansion_refs(op: str, arg: str, escape: str):
    if "$" not in arg:
        return set()
    if op not in {"COPY", "ADD"}:
        return _lex_refs(arg, escape)
    # COPY --from and --exclude are not expanded by the standard frontend;
    # ADD can also expand --checksum. Preserve quotes in raw flag operands.
    refs = set()
    pos = 0
    while arg.startswith("--", pos):
        token = _WORD.match(arg, pos)
        if not token or (token.end() < len(arg) and not arg[token.end()].isspace()):
            return refs
        key, eq, value = token.group()[2:].partition("=")
        if eq and (key in {"chmod", "chown"} or (key == "checksum" and op == "ADD")):
            refs.update(_lex_refs(value, escape))
        pos = token.end()
        while pos < len(arg) and arg[pos].isspace():
            pos += 1
        if not key:
            break
    rest = arg[pos:]
    if rest.startswith("["):
        try:
            words = json.loads(rest)
            if isinstance(words, list) and all(isinstance(w, str) for w in words):
                for word in words:
                    refs.update(_lex_refs(word, escape))
                return refs
        except (ValueError, RecursionError):
            pass
    return refs | _lex_refs(rest, escape)


def _env_bindings(raw: str) -> tuple[bool, set[str]]:
    """Track simple persistent ENV assignments, including legacy key value."""
    try:
        words = _words(raw)
    except ValueError:
        return False, set()
    unset = bool(words and words[0] == "--unset")
    if unset:
        keys = words[1:]
    elif words and "=" not in words[0]:
        keys = words[:1]
    else:
        keys = [w.partition("=")[0] for w in words if "=" in w]
    return unset, {k for k in keys if _IDENT.fullmatch(k)}


def _logical(text: str):
    """Yield (first line, opcode, operands, heredoc digest, active directives)."""
    if "\x00" in text or len(text) > 8 * 1024 * 1024:
        raise ValueError("unsupported or oversized Dockerfile")
    lines = text.removeprefix("\ufeff").split("\n")
    i, active, escape, directives = 0, True, "\\", {}
    while i < len(lines):
        start = i + 1
        s = lines[i].rstrip("\r").lstrip()
        i += 1
        m = _DIRECTIVE.fullmatch(s) if active else None
        if m:
            key, value = m[1].lower(), m[2]
            if key in directives:
                raise ValueError(f"duplicate Dockerfile directive at line {start}")
            if key == "escape":
                if value not in ("\\", "`"):
                    raise ValueError(f"unsupported Dockerfile escape at line {start}")
                escape = value
            elif key == "syntax" and not _FRONTEND.match(value):
                raise ValueError("custom Dockerfile frontend is not supported")
            directives[key] = value
            continue
        active = False
        if not s or s.startswith("#"):
            continue
        parts = []
        while True:
            trimmed = s.rstrip(" \t")
            if trimmed.endswith(escape) and not trimmed.endswith(escape * 2):
                parts.append(trimmed[:-1])
                while i < len(lines):
                    s = lines[i].rstrip("\r")
                    i += 1
                    if s.strip() and not s.lstrip().startswith("#"):
                        break
                else:
                    raise ValueError(f"incomplete continuation at line {start}")
            else:
                parts.append(s)
                break
        fields = "".join(parts).split(None, 1)
        op = fields[0].upper() if fields else ""
        arg = fields[1] if len(fields) == 2 else ""
        doc_parts = []
        inner_op, inner_arg = op, arg
        if op == "ONBUILD":
            sub = arg.split(None, 1)
            inner_op, inner_arg = (sub[0].upper(), sub[1]) if len(sub) == 2 else ("", "")
        if "<<" in inner_arg and inner_op in {"COPY", "ADD", "RUN"}:
            # Docker doesn't open heredocs in JSON/exec form, or for a quoted
            # whole shell token (RUN echo '<<EOF'). Parse only leading syntax.
            try:
                _, rest = _flags(inner_arg)
                is_json = False
                if rest.startswith("["):
                    try:
                        parsed = json.loads(rest)
                        is_json = isinstance(parsed, list) and all(isinstance(s, str) for s in parsed)
                    except (ValueError, RecursionError):
                        pass
                words = [] if is_json else _words(rest)
                for word in words:
                    mark = _REFDOC.fullmatch(word)
                    if not mark:
                        continue
                    term = _unquote(mark[2])
                    body = []
                    while i < len(lines):
                        physical = lines[i]
                        i += 1
                        end = physical.rstrip("\r")
                        if (end.lstrip("\t") if mark[1] else end) == term:
                            break
                        body.append(physical)
                    else:
                        raise ValueError("unterminated heredoc")
                    doc_parts.append(_digest(body))
            except ValueError:
                raise ValueError(f"unsupported or unterminated heredoc at line {start}") from None
        yield start, op, arg, doc_parts, directives


def _argdefs(arg: str) -> list[tuple[str, str | None]]:
    try:
        tokens = shlex.split(arg, comments=False, posix=True)
    except ValueError:
        return []
    out = []
    for word in tokens:
        name, eq, val = word.partition("=")
        if not _IDENT.fullmatch(name):
            return []
        out.append((name, val if eq else None))
    return out


def _bound(names: set[str], definitions: dict) -> tuple[list[str], list]:
    params = set(names)
    hashes = []
    for name in sorted(names):
        if name in definitions:
            fp, deps = definitions[name]
            hashes.append([name, fp])
            params.update(deps)
    if len(params) > 512:
        raise ValueError("too many distinct build arguments in one expression")
    return sorted(params), hashes


def _resolve(ref: str, stages: list, aliases: dict, numeric: bool, pending=None, line=0) -> str | None:
    limit = len(stages) - int(numeric)  # COPY/RUN may not refer to their own stage
    if numeric and re.fullmatch(r"[0-9]{1,8}", ref):
        idx = int(ref)
        key = idx
    else:
        key = ref.lower()
        idx = aliases.get(key)
    if idx is not None and idx < limit:
        return stages[idx]["id"]
    if numeric and pending is not None:
        if idx == limit:
            raise ValueError(f"circular stage reference at line {line}")
        if isinstance(key, int) or _STAGE.fullmatch(key):
            pending.setdefault(key, line)
    return None


def _path_reason(s: str) -> str | None:
    if not s or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in s):
        return "unsupported-path"
    if "$" in s:
        return "variable-path"
    if _REMOTE.match(s) or "://" in s:
        return "remote-or-qualified-source"
    if "\\" in s or "`" in s:
        return "platform-or-escaped-path"
    return None


def _copy(ins: dict, arg: str, heredoc: list, stages: list, aliases: dict, pending: dict) -> None:
    try:
        flags, arg = _flags(arg)
    except ValueError:
        ins["opaque"].append("unsupported-copy-flag")
        return
    uncertain = False
    from_source = False
    for key, val in flags:
        if key == "from":
            from_source = True
            dep = _resolve(val or "", stages, aliases, True, pending, ins["line"])
            if dep is not None:
                ins["deps"].append(dep)
            else:
                ins["opaque"].append("external-or-unresolved-stage")
        elif key == "exclude":
            if not val or _path_reason(val):
                ins["opaque"].append("unsupported-exclude")
                uncertain = True
            else:
                ins["excludes"].append(val)
        elif key == "link":
            if val != "false":
                ins["opaque"].append("independent-link-layer")
        elif key not in {"chmod", "chown", "checksum", "keep-git-dir"}:
            ins["opaque"].append("unsupported-copy-flag")
            uncertain = True
    if heredoc:
        ins["opaque"].append("heredoc")
    if from_source or uncertain or heredoc:
        return
    try:
        if arg.startswith("["):
            try:
                paths = json.loads(arg)
            except json.JSONDecodeError:
                # A leading [abc] is also a valid shell-form glob. A malformed
                # JSON string array, however, must not leak tokens as paths.
                if re.match(r'^\[\s*["\[\{]', arg):
                    raise ValueError
                paths = arg.split()
            if not isinstance(paths, list) or not all(isinstance(s, str) for s in paths):
                raise ValueError
        else:
            # Docker's shell COPY list is split on whitespace, not by a shell.
            # In particular quotes cannot group a filename with spaces; JSON can.
            paths = arg.split()
            if any(c in arg for c in "'\"\\`"):
                raise ValueError
        if len(paths) < 2:
            raise ValueError
    except (ValueError, RecursionError):
        ins["opaque"].append("unsupported-copy-syntax")
        return
    for path in paths[:-1]:
        err = _path_reason(path)
        if err is not None:
            ins["opaque"].append(err)
        else:
            # Standard frontend confines sources to the named context.
            norm = posixpath.normpath("/" + path.lstrip("/")).lstrip("/")
            ins["sources"].append(norm or ".")


def _run(ins: dict, arg: str, stages: list, aliases: dict, pending: dict) -> None:
    ins["opaque"].append("run-environment")
    try:
        flags, _ = _flags(arg)
    except ValueError:
        ins["opaque"].append("unsupported-run-flag")
        return
    for key, val in flags:
        if key == "mount" and val is not None:
            fields = dict(part.partition("=")[::2] for part in val.split(","))
            kind = fields.get("type", "bind")
            ins["opaque"].append("mount-" + kind if kind in {
                "bind", "cache", "secret", "ssh", "tmpfs"
            } else "unsupported-mount")
            if "from" in fields:
                dep = _resolve(fields["from"], stages, aliases, True, pending, ins["line"])
                if dep is None:
                    ins["opaque"].append("external-or-unresolved-stage")
                else:
                    ins["deps"].append(dep)
        elif key not in {"network", "security", "device"}:
            ins["opaque"].append("unsupported-run-flag")


def parse_dockerfile(text: str) -> dict:
    """Return a JSON-safe stage graph, without source lines or literal values.

    Earlier, statically named stages are linked; dynamic, external and unknown
    references remain opaque except known forward references, which fail closed.
    Nonstandard frontends and malformed stage layout
    fail closed using diagnostics containing only location, never input text.
    """
    stages, aliases, globals_, warnings, pending = [], {}, {}, set(), {}
    scopes = {}
    declared, shadowed = set(), set()
    for line, keyword, arg, docs, directives in _logical(text):
        op = keyword if keyword in _OPS else "UNKNOWN"
        ins = dict(op=op, line=line, digest="", sources=[], excludes=[],
                   deps=[], opaque=[], args=[])
        extra = []
        if op == "ARG" and not stages:
            defs = _argdefs(arg)
            if not defs:
                raise ValueError(f"unsupported global ARG at line {line}")
            for name, default in defs:
                if default is not None or name not in globals_:
                    transitive, hashes = _bound(_refs(default or ""), globals_)
                    globals_[name] = (_digest(name, default, hashes), transitive)
            continue
        if op == "FROM":
            try:
                flags, rest = _flags(arg)
            except ValueError:
                raise ValueError(f"unsupported FROM syntax at line {line}") from None
            words = rest.split()
            if not (len(words) == 1 or (len(words) == 3 and words[1].upper() == "AS")):
                raise ValueError(f"unsupported FROM syntax at line {line}")
            idx = len(stages)
            stage_id = words[2].lower() if len(words) == 3 else str(idx)
            if len(words) == 3 and (not _STAGE.fullmatch(stage_id) or stage_id in aliases):
                raise ValueError(f"unsupported or duplicate stage name at line {line}")
            forward_line = pending.get(idx) or pending.get(stage_id)
            if forward_line is not None:
                raise ValueError(f"forward stage reference at line {forward_line} is not supported; "
                                 "place the dependency stage before the consumer")
            base = _resolve(words[0], stages, aliases, False)
            parent_args, parent_env = scopes.get(base, (set(), set()))
            declared, shadowed = set(parent_args), set(parent_env)
            scopes[stage_id] = (declared, shadowed)
            if base is not None:
                ins["deps"].append(base)
            elif words[0].lower() != "scratch":
                ins["opaque"].append("dynamic-base" if "$" in words[0] else "external-base")
            if any(k != "platform" for k, _ in flags):
                ins["opaque"].append("unsupported-from-flag")
            ins["args"], hashes = _bound(_refs(arg), globals_)
            extra = [sorted(directives.items()), hashes]
            stages.append(dict(id=stage_id, index=idx, base_stage=base, instructions=[]))
            if len(words) == 3:
                aliases[stage_id] = idx
        elif not stages:
            raise ValueError(f"expected FROM at line {line}")
        elif op in ("COPY", "ADD"):
            _copy(ins, arg, docs, stages, aliases, pending)
        elif op == "RUN":
            _run(ins, arg, stages, aliases, pending)
            if docs:
                ins["opaque"].append("heredoc")
        elif op == "ARG":
            defs = _argdefs(arg)
            if not defs:
                ins["opaque"].append("unsupported-arg")
            for name, default in defs:
                ins["args"].append(name)
                declared.add(name)
                if default is None and name in globals_:
                    extra.append([name, globals_[name][0]])
        elif op == "ONBUILD":
            ins["opaque"].append("onbuild-trigger")
        elif op == "UNKNOWN":
            ins["opaque"].append("unsupported-instruction")
        if op in _EXPANDING and declared:
            # Only declared, unshadowed arguments are possible inputs here;
            # FROM-local inheritance is independent of COPY --from edges.
            refs = _expansion_refs(op, arg, directives.get("escape", "\\"))
            ins["args"].extend(sorted((refs & declared) - shadowed))
        if op == "ENV":
            # Earlier bindings determine expansion in this instruction. Then
            # apply all its assignments for later instructions and child stages.
            unset, keys = _env_bindings(arg)
            (shadowed.difference_update if unset else shadowed.update)(keys)
        if len(declared) + len(shadowed) > 4096 or len(stages) > 512:
            raise ValueError("Dockerfile scope exceeds supported size")
        # Do not record raw directive values, command strings or image names.
        ins["digest"] = _digest(keyword, arg, docs, extra)
        for key in ("opaque", "deps", "args", "sources", "excludes"):
            ins[key] = list(dict.fromkeys(ins[key]))
        for reason in ins["opaque"]:
            if reason.startswith("unsupported-") or reason in {
                "variable-path", "platform-or-escaped-path", "onbuild-trigger",
                "dynamic-base", "external-or-unresolved-stage",
            }:
                warnings.add(f"line {line}: {reason}")
        stages[-1]["instructions"].append(ins)
    if not stages:
        raise ValueError("Dockerfile has no FROM stage")
    return {"stages": stages, "warnings": sorted(warnings)}
