"""Evidence-first comparison of two BuildWhy local snapshots (schema 1)."""
from __future__ import annotations

import difflib
import json
import heapq
import re

from .progress import CATEGORIES, METRICS

_HEX = re.compile(r"[a-f0-9]{64}\Z")
_DOMAIN = re.compile(r"(?:sha256-v1|hmac-sha256-v1:[a-f0-9]{64})\Z")
_STAGE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,254}\Z")
_OPS = frozenset("""ADD ARG CMD COPY ENTRYPOINT ENV EXPOSE FROM HEALTHCHECK LABEL
MAINTAINER ONBUILD RUN SHELL STOPSIGNAL USER VOLUME WORKDIR UNKNOWN""".split())
# Human guidance is a fixed allowlist, not a passthrough of snapshot strings.
_COVERAGE_HINTS = {
    "variable-path": "the source path contains a variable; its resolved files were not captured",
    "dynamic-base": "the resolved base is unknown; check the build argument and resolved image digest",
    "external-or-unresolved-stage": "the external image or named context was not inspected",
    "mount-bind": "bind-mounted input contents were not captured for this RUN",
    "remote-or-qualified-source": "the remote or qualified source was not fetched",
    "unsupported-copy-flag": "the copy flags are not fully modeled",
    "unsupported-copy-syntax": "this copy expression is outside the supported subset",
    "unsupported-exclude": "the instruction's exclude pattern is not fully modeled",
    "onbuild-trigger": "inherited ONBUILD triggers were not evaluated",
    "external-base": "the resolved base-image digest was not recorded",
    "mount-cache": "cache mount contents are not captured; mount state is not a cache-key verdict",
    "mount-secret": "secret values are intentionally not inspected; changing a secret alone is not a Docker cache bust",
    "mount-ssh": "SSH mount and remote state are not inspected",
    "run-environment": "RUN network responses and filesystem outputs were not observed",
}

_ARG = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,254}\Z")
_PARAM = re.compile(r"(?:arg:[A-Za-z_][A-Za-z0-9_]{0,254}|platform)\Z")

_MAX_FINDINGS = 256
_FILES_PER_KIND = 40
_TOTAL_FILE_SAMPLES = 512


def _check(ok):
    if not ok:
        raise ValueError("invalid or oversized BuildWhy snapshot (expected schema 1)")


def _string(value, maxlen):
    return isinstance(value, str) and len(value) <= maxlen and "\0" not in value


def _matches(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _listof(obj, key, limit, check):
    value = obj.get(key)
    _check(isinstance(value, list) and len(value) <= limit and all(map(check, value)))


def validate_snapshot(snapshot):
    """Reject incompatible structure or unbounded data; never echo source values."""
    _check(isinstance(snapshot, dict))
    _check(type(snapshot.get("schema_version")) is int and snapshot["schema_version"] == 1)
    _check(_matches(snapshot.get("fingerprint_domain", "sha256-v1"), _DOMAIN))
    _check(snapshot.get("ignore_digest") == "" or _matches(snapshot.get("ignore_digest"), _HEX))
    _listof(snapshot, "warnings", 10000, lambda w: _string(w, 65536))
    params = snapshot.get("parameters")
    _check(isinstance(params, dict) and len(params) <= 4096)
    _check(all(_matches(k, _PARAM) and _matches(v, _HEX) for k, v in params.items()))
    p = snapshot.get("progress")
    if p is not None:
        _check(isinstance(p, dict))
        _check(all(type(p.get(k)) is int and 0 <= p[k] <= 200_000_000 for k in METRICS))
        _check(p["vertices"] == sum(p[k] for k in CATEGORIES))
    stages = snapshot.get("stages")
    _check(isinstance(stages, list) and 0 < len(stages) <= 512)
    past = set()
    total_ops = total_inputs = 0
    for index, stage in enumerate(stages):
        _check(isinstance(stage, dict))
        sid = stage.get("id")
        _check(_matches(sid, _STAGE) and sid not in past)
        _check(type(stage.get("index")) is int and stage["index"] == index)
        base = stage.get("base_stage")
        _check(base is None or (_matches(base, _STAGE) and base in past))
        ops = stage.get("instructions")
        _check(isinstance(ops, list) and 0 < len(ops) <= 10000)
        total_ops += len(ops)
        _check(total_ops <= 25000)
        prev_line = 0
        for i, op in enumerate(ops):
            _check(isinstance(op, dict) and isinstance(op.get("op"), str) and op["op"] in _OPS)
            _check((op["op"] == "FROM") == (i == 0))
            line = op.get("line")
            _check(type(line) is int and prev_line < line <= 20_000_000)
            prev_line = line
            _check(_matches(op.get("digest"), _HEX))
            _listof(op, "deps", 512, lambda d: _matches(d, _STAGE) and d in past)
            _listof(op, "args", 4096, lambda a: _matches(a, _ARG))
            _listof(op, "opaque", 128, lambda v: _string(v, 512))
            for key in ("sources", "excludes"):
                _listof(op, key, 4096, lambda v: _string(v, 4096))
            inputs = op.get("inputs")
            _check(isinstance(inputs, dict))
            total_inputs += len(inputs)
            _check(total_inputs <= 1_000_000)
            for path, value in inputs.items():
                _check(_string(path, 4096) and bool(path) and not path.startswith("/")
                       and ".." not in path.split("/") and _matches(value, _HEX))
        past.add(sid)
    target = snapshot.get("target")
    _check(target is None or (_matches(target, _STAGE) and target in past))


def _model(snap):
    stages = {s["id"]: s for s in snap["stages"]}
    target = snap.get("target") or snap["stages"][-1]["id"]
    parents = {}
    for name, s in stages.items():
        deps = {d for op in s["instructions"] for d in op["deps"]}
        if s["base_stage"] is not None:
            deps.add(s["base_stage"])
        parents[name] = deps
    active = {target}
    for name in reversed(stages):
        if name in active:
            active.update(parents[name])
    return stages, target, parents, active


def _align(old, new):
    """Align unchanged instruction identities; avoid inventing file diffs on edits.

    Strip common ends first. Bound SequenceMatcher's quadratic worst case on
    repeated instructions. For large ambiguous middles, use one structural
    finding rather than a cascade of arbitrary per-line edits.
    """
    lo = 0
    a = [(i["op"], i["digest"]) for i in old]
    b = [(i["op"], i["digest"]) for i in new]
    while lo < min(len(a), len(b)) and a[lo] == b[lo]:
        yield "equal", lo, lo
        lo += 1
    hi, hj = len(a), len(b)
    while hi > lo and hj > lo and a[hi - 1] == b[hj - 1]:
        hi -= 1
        hj -= 1
    if (hi - lo) * (hj - lo) > 1_000_000:
        yield "block", lo, lo
    else:
        matcher = difflib.SequenceMatcher(None, a[lo:hi], b[lo:hj], autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            i1, i2, j1, j2 = lo+i1, lo+i2, lo+j1, lo+j2
            if tag == "equal":
                for i, j in zip(range(i1, i2), range(j1, j2)):
                    yield "equal", i, j
            elif tag == "replace" and i2-i1 == j2-j1:
                for i, j in zip(range(i1, i2), range(j1, j2)):
                    yield "replace", i, j
            else:
                for i in range(i1, i2):
                    yield "delete", i, j1
                for j in range(j1, j2):
                    yield "insert", i1, j
    for i, j in zip(range(hi, len(a)), range(hj, len(b))):
        yield "equal", i, j


def _file_changes(left, right, budget):
    if left == right:
        return None
    fields = {"added": [], "removed": [], "changed": []}
    counts = dict.fromkeys(fields, 0)
    # Sample/count without building a full union or sorting a million mostly
    # unchanged paths. nsmallest holds no more than the display limit.
    for cat, candidates in (
        ("added", (p for p in right if p not in left)),
        ("removed", (p for p in left if p not in right)),
        ("changed", (p for p, digest in left.items() if p in right and right[p] != digest)),
    ):
        def counted():
            for path in candidates:
                counts[cat] += 1
                yield path
        if budget[0]:
            fields[cat] = heapq.nsmallest(min(_FILES_PER_KIND, budget[0]), counted())
            budget[0] -= len(fields[cat])
        else:
            counts[cat] = sum(1 for _ in candidates)
    return {"files": fields, "file_counts": counts}


def compare_snapshots(old: dict, new: dict) -> dict:
    """Compare like targets. Report static evidence separately from solve observations."""
    validate_snapshot(old)
    validate_snapshot(new)
    if old.get("fingerprint_domain", "sha256-v1") != new.get("fingerprint_domain", "sha256-v1"):
        raise ValueError("fingerprint domains differ; recapture both with the same key and mode")
    before, old_target, _, old_active = _model(old)
    after, target, parents, active = _model(new)
    ignore_changed = old["ignore_digest"] != new["ignore_digest"]
    limits = [
        "Snapshot differences are observed inputs, not a cache-miss verdict or execution order.",
        "Eviction, missing cache imports, moving base images, external contexts and RUN side effects are not proven here.",
        "Downstream stages are possible impacts; unchanged copied outputs or independent layers can still hit cache.",
    ]
    result = {
        "report_schema_version": 1, "status": "no_observed_change",
        "target": target, "previous_target": old_target,
        "findings": [], "finding_count": 0, "first_changes": [], "affected_stages": [],
        "parameter_changes": [], "parameter_change_count": 0, "ignore_rules_changed": ignore_changed,
        "coverage": {
            "active_stages": len(active),
            "opaque_instructions": sum(bool(op["opaque"]) for s in new["stages"]
                                       if s["id"] in active for op in s["instructions"]),
            "capture_warnings": {"old": len(old["warnings"]), "new": len(new["warnings"])},
        },
        "progress": {kind: ({k: snap["progress"][k] for k in METRICS}
                            if snap.get("progress") is not None else None)
                     for kind, snap in (("old", old), ("new", new))},
        "limitations": limits,
    }
    examples = {}
    for stage in new["stages"]:
        if stage["id"] in active:
            for op in stage["instructions"]:
                for code in op["opaque"]:
                    if code in _COVERAGE_HINTS and code not in examples:
                        examples[code] = {"stage": stage["id"], "op": op["op"],
                                          "line": op["line"], "hint": _COVERAGE_HINTS[code]}
    result["coverage"]["examples"] = [examples[k] for k in _COVERAGE_HINTS if k in examples][:4]
    if old_target != target:
        result["status"] = "target_changed"
        limits.append("Different effective targets: no step-level comparison or causal ranking was attempted.")
        return result
    direct = set()
    param_names = sorted(name for name in old["parameters"].keys() | new["parameters"].keys()
                         if old["parameters"].get(name) != new["parameters"].get(name))
    changed_args = {name[4:] for name in param_names if name.startswith("arg:")}
    declarations = {}
    uses = {}
    stage_scope = {}
    sample_budget = [_TOTAL_FILE_SAMPLES]

    def add(sid, kind, op, index, *, source="new", extra=None):
        finding = {"kind": kind, "stage": sid, "index": index, "line": op["line"],
                   "line_source": source, "op": op["op"]}
        if sid not in direct:
            result["first_changes"].append(dict(finding))
        direct.add(sid)
        result["finding_count"] += 1
        if len(result["findings"]) < _MAX_FINDINGS:
            result["findings"].append({**finding, **(extra or {})})

    for sid, s in after.items():
        if sid not in active:
            continue
        current = s["instructions"]
        # ARG declarations are inherited via FROM, never via COPY --from.
        # Docker puts declared args in the environment of subsequent RUNs; an
        # ENV override or special arg can still make a difference immaterial.
        scope = stage_scope.get(s["base_stage"], set()).copy()
        pending = scope.copy()
        for op in current:
            named = changed_args.intersection(op["args"])
            if op["op"] == "ARG":
                for arg in named:
                    declarations.setdefault(arg, set()).add(sid)
                scope.update(named)
                pending.update(named)
                continue
            possible = named | pending if op["op"] == "RUN" else named
            for arg in possible:
                use = uses.setdefault(arg, {})
                if sid not in use:
                    use[sid] = (op["line"], op["op"],
                                "possible_run_environment" if op["op"] == "RUN"
                                else "referenced_in_instruction")
            if op["op"] == "RUN":
                pending.clear()
        stage_scope[sid] = scope
        if sid not in before:
            add(sid, "stage_added", current[0], 0)
            continue
        if sid not in old_active:
            # Inactive branches intentionally have no stored file paths. A new
            # graph edge is evidence; fabricated per-file additions are not.
            add(sid, "stage_newly_reachable", current[0], 0)
            continue
        previous = before[sid]["instructions"]
        for mode, i, j in _align(previous, current):
            if mode == "delete":
                add(sid, "instruction_removed", previous[i], i, source="old")
            elif mode == "insert":
                add(sid, "instruction_added", current[j], j)
            elif mode in ("replace", "block"):
                add(sid, "instruction_changed" if mode == "replace" else "instruction_block_changed",
                    current[j], j)
            else:
                prev, cur = previous[i], current[j]
                if (set(prev["deps"]) != set(cur["deps"]) or
                    (j == 0 and before[sid]["base_stage"] != s["base_stage"])):
                    add(sid, "stage_dependency_changed", cur, j)
                files = _file_changes(prev["inputs"], cur["inputs"], sample_budget)
                if files:
                    add(sid, "local_inputs_changed", cur, j, extra=files)

    param_effect = False
    potential = set(direct)
    result["parameter_change_count"] = len(param_names)
    for name in param_names:
        arg = name.removeprefix("arg:")
        sites = uses.get(arg, {})
        stage_names = list(sites)
        if name == "platform":
            relevance = "build_platform"
            potential.update(active)
            param_effect = True
        elif sites:
            relevance = "declared_or_referenced"
            potential.update(stage_names)
            param_effect = True
        elif arg in declarations:
            relevance = "declared_without_modeled_use"
            stage_names = sorted(declarations[arg])
        else:
            relevance = "no_reference_identified"
        if len(result["parameter_changes"]) < 256:
            result["parameter_changes"].append({
                "name": name, "relevance": relevance, "stage_count": len(stage_names),
                "stages": stage_names[:32],
                "candidate_uses": [{"stage": s, "line": sites[s][0], "op": sites[s][1],
                                    "evidence": sites[s][2]} for s in list(sites)[:32]],
            })
    for sid in after:
        if sid in active and parents[sid] & potential:
            potential.add(sid)
    result["affected_stages"] = [s for s in after if s in potential]
    if direct or param_effect:
        result["status"] = "changes_detected"
    if result["parameter_changes"]:
        limits.append("Parameter changes are not cache verdicts: an ARG declaration is not necessarily a use; some build arguments have special behavior.")
    if ignore_changed:
        limits.append("The selected ignore rules changed. Only a difference in matched inputs identifies a local selection change; it does not prove which rule caused it.")
    return result


def _display(s, maxlen=200):
    # Escape terminals, newlines, bidi controls, and unrepresentable filenames.
    sample = s[:maxlen] + ("…" if len(s) > maxlen else "")
    quoted = json.dumps(sample, ensure_ascii=False)
    return "".join(c if c.isprintable() else json.dumps(c, ensure_ascii=True)[1:-1]
                   for c in quoted)


def format_report(report: dict) -> str:
    """Short bounded terminal rendering. File and stage names are quoted safely."""
    r = report
    lines = ["BuildWhy | target " + _display(r["target"])]
    status = r["status"]
    if status == "target_changed":
        lines += ["Targets differ (previous: " + _display(r["previous_target"]) + ").",
                  "Compare snapshots of the same effective target for step-level evidence."]
    elif status == "no_observed_change":
        lines += ["No change in modeled inputs was identified for this target.",
                  "A rebuild is still possible. Check cache import/export, cache retention, resolved base image and build flags."]
    else:
        lines += ["Observed changes (not proof of a cache miss)."]
    if r["first_changes"]:
        lines += ["First directly observed change in each stage, in Dockerfile order (not runtime order):"]
        for f in r["first_changes"][:12]:
            source = "previous " if f["line_source"] == "old" else ""
            lines += [f'  {_display(f["stage"])}: {f["op"]} at {source}line {f["line"]} ({f["kind"].replace("_", " ")})']
    if r["findings"]:
        remaining_paths = 20
        for f in r["findings"][:12]:
            if f["kind"] != "local_inputs_changed":
                if f not in r["first_changes"]:
                    side = "previous " if f["line_source"] == "old" else ""
                    lines += [f'  {_display(f["stage"])} {f["op"]}, {side}line {f["line"]}: '
                              + f["kind"].replace("_", " ")]
                continue
            lines += [f'  {_display(f["stage"])} {f["op"]}, line {f["line"]}:']
            counts = f["file_counts"]
            for cat in ("changed", "added", "removed"):
                if not counts[cat]:
                    continue
                names = f["files"][cat][:remaining_paths]
                remaining_paths -= len(names)
                tail = ", ".join(_display(p) for p in names)
                lines += [f'    {cat} ({counts[cat]}): ' + (tail or "(see JSON report)") +
                          (" …" if len(names) < counts[cat] else "")]
        if r["finding_count"] > 12:
            lines += [f'  {r["finding_count"]} total findings. See --format json for bounded details.']
    for item in r["parameter_changes"][:12]:
        desc = {"build_platform": "build platform", "declared_or_referenced": "possible instruction input",
                "declared_without_modeled_use": "declared, but no modeled use",
                "no_reference_identified": "no reference identified in this target"}[item["relevance"]]
        stages = ", ".join(_display(s) for s in item["stages"][:8])
        lines += [f'Parameter changed: {_display(item["name"])} ({desc}' + (f': {stages}' if stages else '') + ")."]
        for site in item["candidate_uses"][:4]:
            lines += [f'  First candidate in {_display(site["stage"])}: {site["op"]}, '
                      f'line {site["line"]} ({site["evidence"].replace("_", " ")}).']
    if r["parameter_change_count"] > 12:
        lines += [f'  {r["parameter_change_count"]} parameter differences; see JSON for bounded details.']
    if r["ignore_rules_changed"]:
        lines += ["Ignore rules changed; rule changes alone do not establish a cache miss."]
    if r["affected_stages"]:
        stages = ", ".join(_display(s) for s in r["affected_stages"][:24])
        lines += ["Potentially affected stages: " + stages + (" …" if len(r["affected_stages"]) > 24 else "")]
    for label, progress in r["progress"].items():
        if progress is not None:
            vals = ", ".join(f'{progress[k]} {k.replace("_", " ")}' for k in CATEGORIES)
            lines += [f"{label.capitalize()} progress (all solve vertices, not matched to steps): {vals}."]
            if progress["unrecognized_records"]:
                lines += [f'  {progress["unrecognized_records"]} unrecognized progress records omitted.']
    c = r["coverage"]
    if c["opaque_instructions"] or any(c["capture_warnings"].values()):
        lines += [f'Coverage: {c["opaque_instructions"]} instructions with unmodeled inputs; '
                  f'{c["capture_warnings"]["old"]}/{c["capture_warnings"]["new"]} old/new capture warnings.']
    if status == "no_observed_change":
        for entry in c["examples"]:
            lines += [f'  {_display(entry["stage"])} {entry["op"]} at line {entry["line"]}: '
                      + entry["hint"] + "."]
    lines += ["Snapshots cannot establish eviction, external input changes, or what an opaque RUN did."]
    return "\n".join(lines)
