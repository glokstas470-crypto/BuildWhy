"""Fingerprint a POSIX local directory, not a BuildKit cache key.

Only file type, permission bits, ordinary file bytes, and the literal target of
a link participate. No timestamps, uid/gid, xattrs or hardlink topology. Path
names and digests are sensitive metadata; deterministic hashes are not redaction.
.git directories/files are always private. A clean, quiescent checkout is required:
openat/no-follow and stat checks catch common races, not every cross-file change.
"""
from __future__ import annotations

import hashlib
import os
import posixpath
import stat
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Iterable

_MAX_ENTRIES = 1_000_000
_MAX_DEPTH = 160
_MAX_RULES = 4096
_MAX_PATTERN = 4096
_CHUNK = 1024 * 1024


def _require_posix():
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW") or os.scandir not in os.supports_fd:
        raise ValueError("Safe local scanning requires POSIX directory descriptors; use Linux or WSL.")


def _absolute(root):
    return Path(os.path.abspath(root))


def _rel(root, file):
    p = Path(file)
    try:
        return _absolute(p if p.is_absolute() else root / p).relative_to(root)
    except ValueError:
        raise ValueError("The requested file must be inside the local build context.") from None


@contextmanager
def _directory(parts, parent=None):
    """Open every component relative to a held directory; never cross a symlink."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags) if parent is None else os.dup(parent)
    try:
        for component in parts:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _identity(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _digest(tag, mode):
    return hashlib.sha256(b"buildwhy:entry:v1\0" + tag + stat.S_IMODE(mode).to_bytes(2, "big"))


def _regular(parent, name, seen, *, limit=None, digest=None):
    """Reject type changes, blocking special files, truncated/growing input."""
    if not stat.S_ISREG(seen.st_mode):
        raise ValueError("Expected an ordinary file, not a symlink or special file.")
    if limit is not None and seen.st_size > limit:
        raise ValueError("A build control file exceeds the supported size limit.")
    data = bytearray() if digest is None else None
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        if _identity(os.fstat(fd)) != _identity(seen):
            raise ValueError("Context changed while scanning; retry with a stable checkout.")
        remaining = seen.st_size
        while remaining:
            block = os.read(fd, min(remaining, _CHUNK))
            if not block:
                raise ValueError("Context changed while scanning; retry with a stable checkout.")
            remaining -= len(block)
            if digest is None:
                data.extend(block)
            else:
                digest.update(block)
        if os.read(fd, 1) or _identity(os.fstat(fd)) != _identity(seen):
            raise ValueError("Context changed while scanning; retry with a stable checkout.")
    finally:
        os.close(fd)
    return bytes(data) if data is not None else digest.hexdigest()


def _control(fd, file, limit, *, optional=False):
    if not file.parts:
        raise ValueError("A control file path cannot be the context root.")
    with _directory(file.parts[:-1], fd) as parent:
        try:
            info = os.stat(file.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if optional:
                return None
            raise
        return _regular(parent, file.name, info, limit=limit)


def read_context_file(root: Path, file: Path, *, max_bytes=8 * 1024 * 1024) -> bytes:
    """Read in-context non-link Dockerfile/control file without following symlinks."""
    _require_posix()
    root = _absolute(root)
    try:
        with _directory(root.parts[1:]) as fd:
            return _control(fd, _rel(root, file), max_bytes)
    except OSError:
        raise ValueError("Cannot safely read the requested local build control file.") from None


def _class_char(s, i):
    if i < len(s) and s[i] == "\\":
        i += 1
    elif i < len(s) and s[i] in "-]":
        raise ValueError("Invalid character class in path pattern.")
    if i >= len(s):
        raise ValueError("Unterminated character class in path pattern.")
    return s[i], i + 1


# POSIX Go-style filepath matching within a single path component. Keep
# '*' iterative (no potentially exponential regular expressions on CI input).
def _tokens(s):
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        i += 1
        if c in "*?":
            if c != "*" or not out or out[-1] != ("*",):
                out.append((c,))
        elif c == "[":
            negate = i < len(s) and s[i] == "^"
            i += int(negate)
            spans = []
            while i < len(s) and (s[i] != "]" or not spans):
                lo, i = _class_char(s, i)
                hi = lo
                if i < len(s) and s[i] == "-":
                    hi, i = _class_char(s, i + 1)
                spans.append((lo, hi))
            if not spans or i >= len(s):
                raise ValueError("Unterminated character class in path pattern.")
            i += 1
            out.append(("[", negate, tuple(spans)))
        else:
            if c == "\\":
                if i >= len(s):
                    raise ValueError("Invalid trailing escape in path pattern.")
                c = s[i]
                i += 1
            out.append(("=", c))
    if all(t[0] == "=" for t in out):
        return "".join(t[1] for t in out)
    return tuple(out)


def _component(tokens, name):
    if isinstance(tokens, str):
        return name == tokens
    j = i = 0
    star = -1
    restart = 0
    while i < len(name):
        if j < len(tokens):
            t = tokens[j]
            if t[0] == "*":
                star, restart, j = j, i, j + 1
                continue
            c = name[i]
            if (t[0] == "?" or (t[0] == "=" and t[1] == c)
                    or (t[0] == "[" and (any(a <= c <= b for a, b in t[2]) != t[1]))):
                i += 1
                j += 1
                continue
        if star < 0:
            return False
        restart += 1
        i, j = restart, star + 1
    return all(t[0] == "*" for t in tokens[j:])


class _Pattern:
    def __init__(self, pattern, *, globstar=False):
        if len(pattern) > _MAX_PATTERN:
            raise ValueError("A path pattern exceeds the supported length.")
        self.parts = []
        self.prefix = []
        prefix = True
        for item in pattern.split("/"):
            if globstar and item == "**":
                tokens = None
            else:
                if globstar and "**" in item:
                    raise ValueError("Ignore/exclude supports ** only as a complete path component.")
                tokens = _tokens(item)
            self.parts.append(tokens)
            if prefix and isinstance(tokens, str):
                self.prefix.append(tokens)
            else:
                prefix = False
        self.literal = "/".join(self.prefix) if prefix else None

    def exact(self, parts):
        if self.literal is not None:
            return tuple(self.prefix) == parts
        if None not in self.parts:
            return len(parts) == len(self.parts) and all(
                _component(t, n) for t, n in zip(self.parts, parts))
        # Dynamic programming over path components. A trailing '/**' requires
        # at least one descendant (directory 'foo' itself != 'foo/**').
        possible = {0}
        for idx, t in enumerate(self.parts):
            if not possible:
                return False
            if t is None:
                start = min(possible) + int(idx == len(self.parts) - 1)
                possible = set(range(start, len(parts) + 1))
            else:
                possible = {i + 1 for i in possible if i < len(parts) and _component(t, parts[i])}
        return len(parts) in possible


def _rules(lines, *, ignore):
    rules = []
    for original in lines:
        if ignore and original.startswith("#"):
            continue
        p = original.strip() if ignore else original
        if not p:
            continue
        negated = p.startswith("!")
        if negated:
            p = p[1:].strip()
            if not p:
                raise ValueError("An empty negation is not a valid path rule.")
        p = posixpath.normpath(p).strip("/")
        if p in ("", "."):
            continue
        rules.append((negated, _Pattern(p, globstar=True)))
        if len(rules) > _MAX_RULES:
            raise ValueError("Too many path rules for a local diagnostic snapshot.")
    return rules


def _decision(parts, rules, parents=()):
    """Return ignore decision and inherited pattern matches for child entries."""
    ignored = False
    matches = []
    for i, (negated, pat) in enumerate(rules):
        # Match the engine's parent-state matcher: do not let an exception
        # that had nothing to undo on an ancestor unset a later child rule.
        match = bool(parents and parents[i])
        if not match and negated == ignored:
            match = pat.exact(parts)
        matches.append(match)
        if match:
            ignored = not negated
    return ignored, matches


def _could_reinclude(parts, rules):
    for negated, pattern in rules:
        if negated:
            n = min(len(parts), len(pattern.prefix))
            if parts[:n] == tuple(pattern.prefix[:n]):
                return True
    return False


def _source_pattern(source):
    if not source:
        raise ValueError("An empty local source cannot be fingerprinted.")
    norm = posixpath.normpath("/" + source.lstrip("/")).lstrip("/")
    return _Pattern(norm) if norm else None


def _scan_plan(sources):
    """Trie of literal prefixes. None means scan everything below this node.

    Wildcards end a prefix, so the optimization can over-read but not omit
    candidates (including a matching directory's children). Empty {} is a
    valid plan when a target has no modeled local sources.
    """
    if sources is None:
        return None
    root = {}
    nodes = 0
    for source in sources:
        pat = _source_pattern(source)
        if pat is None or not pat.prefix:
            return None
        branch = root
        for part in pat.prefix[:-1]:
            if part not in branch:
                branch[part] = {}
                nodes += 1
            branch = branch[part]
            if branch is None:
                break
        else:
            last = pat.prefix[-1]
            if last not in branch:
                nodes += 1
            branch[last] = None
        if nodes > 32768:
            return None  # conservative bounded fallback for very large recipes
    return root


def scan_context(root: Path, dockerfile: Path, *, exclude_paths=(), sources=None) -> tuple[dict[str, str], list[str], str]:
    """Return sorted local path fingerprints, safe warnings, and active rules digest.

    A relative dockerfile/exclusion is relative to the context. Outside exclusions
    have no effect. An excluded directory is never descended. .dockerignore and
    sibling NAME.dockerignore obey last match, root anchoring, and negation.
    Non-UTF-8 ignore files, embedded globstars, and unstable/unreadable inputs
    fail explicitly rather than accidentally disclosing an ignored filename.
    """
    _require_posix()
    root = _absolute(root)
    file = _rel(root, dockerfile)
    excluded = set()
    for path in exclude_paths:
        p = Path(path)
        absolute = _absolute(p if p.is_absolute() else root / p)
        if absolute.is_relative_to(root):
            excluded.add(absolute.relative_to(root).as_posix())
    if "." in excluded:
        raise ValueError("Cannot exclude the entire context.")
    plan = _scan_plan(sources)
    warnings = set()
    result = {}
    try:
        with _directory(root.parts[1:]) as root_fd:
            def read_rules():
                for candidate in (Path(str(file) + ".dockerignore"), Path(".dockerignore")):
                    raw = _control(root_fd, candidate, _CHUNK, optional=True)
                    if raw is not None:
                        return raw
                return None

            raw = read_rules()
            try:
                lines = (raw or b"").decode("utf-8-sig").split("\n")
            except UnicodeDecodeError:
                raise ValueError("The active ignore file must be UTF-8.") from None
            rules = _rules(lines, ignore=True)
            rules_digest = hashlib.sha256(raw).hexdigest() if raw is not None else ""

            # Scan directory names incrementally; even a single extremely wide
            # directory cannot allocate an unbounded list before our quota.
            visited = 0

            def walk(fd, parent_parts, inherited, branch):
                nonlocal visited
                before = _identity(os.fstat(fd))
                with os.scandir(fd) as entries:
                    for entry in entries:
                        visited += 1
                        if visited > _MAX_ENTRIES:
                            raise ValueError("Context exceeds the visited entry limit; narrow the context.")
                        if branch is None or entry.name in branch:
                            visit(fd, parent_parts, inherited, entry.name,
                                  None if branch is None else branch[entry.name])
                if _identity(os.fstat(fd)) != before:
                    raise ValueError("Context changed during traversal; retry with a stable checkout.")

            def visit(fd, parent_parts, inherited, name, branch):
                parts = (*parent_parts, name)
                rel = "/".join(parts)
                if name == ".git" or rel in excluded:
                    return
                ignored, parents = _decision(parts, rules, inherited)
                if ignored and not _could_reinclude(parts, rules):
                    return
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                mode = info.st_mode
                if stat.S_ISDIR(mode):
                    if len(parts) > _MAX_DEPTH:
                        raise ValueError("Context exceeds the supported directory depth.")
                    previous = len(result)
                    with _directory((name,), fd) as child:
                        if _identity(os.fstat(child)) != _identity(info):
                            raise ValueError("Context changed during directory traversal.")
                        walk(child, parts, parents, branch)
                    if not ignored or len(result) > previous:
                        result[rel] = _digest(b"d", mode).hexdigest()
                elif not ignored:
                    if branch is not None and not stat.S_ISLNK(mode):
                        return  # only its descendants could match, but this is not a directory
                    if stat.S_ISREG(mode):
                        result[rel] = _regular(fd, name, info, digest=_digest(b"f", mode))
                    elif stat.S_ISLNK(mode):
                        target = os.readlink(name, dir_fd=fd)
                        if _identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != _identity(info):
                            raise ValueError("Context changed during symlink inspection.")
                        digest = _digest(b"l", mode)
                        digest.update(os.fsencode(target))
                        result[rel] = digest.hexdigest()
                        warnings.add("Symlinks are fingerprinted as links, not followed; resolved COPY sources may differ.")
                    else:
                        warnings.add("Special files were skipped; context coverage is partial.")


            if plan is None or plan:
                walk(root_fd, (), (), plan)
            if read_rules() != raw:
                raise ValueError("Ignore rules changed during traversal; retry the snapshot.")
    except OSError:
        raise ValueError("Cannot safely scan local context; check access, symlinks, and concurrent changes.") from None
    return dict(sorted(result.items())), sorted(warnings), rules_digest


def select_sources(paths: dict[str, str], sources: list[str], excludes: Iterable[str] = ()) -> dict[str, str]:
    """Select local COPY/ADD candidates; does not access the filesystem.

    Ordinary wildcards don't cross '/'. A match on a directory selects its
    children. --exclude candidates are interpreted relative to a matched source
    directory; root candidates also support the documented hom* / *.txt case.
    """
    rules = _rules(excludes, ignore=False)
    patterns = [_source_pattern(src) for src in sources]

    @lru_cache(maxsize=8192)
    def matches_root(parts):
        return any((p is None and not parts) or (p is not None and p.exact(parts)) for p in patterns)

    @lru_cache(maxsize=8192)
    def excluded(parts):
        if not rules or not parts:
            return False
        # Use the same conditional parent state as the context walker.
        parents = ()
        for i in range(1, len(parts) + 1):
            ignored, parents = _decision(parts[:i], rules, parents)
        return ignored

    selected = {}
    for path in sorted(paths):
        parts = tuple(path.split("/"))
        for cut in range(len(parts) + 1):
            if matches_root(parts[:cut]):
                rel = parts[cut:] or parts[-1:]
                if not excluded(rel):
                    selected[path] = paths[path]
                    break
    return selected
