"""Live release gate for the bundled scratch fixture, not a general BuildKit parser."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/demo/context"
PLATFORM = "linux/amd64"
CASES = ("baseline", "warm", "mtime-only", "ignored-only", "unreachable-only", "included-edit")
LABELS = {"website": "COPY web/ /site/", "release": "COPY --from=website /site/ /srv/"}
RECIPE = ("FROM scratch AS manual\nCOPY docs/ /manual/\n\nFROM scratch AS website\n"
          "COPY web/ /site/\n\nFROM scratch AS release\nCOPY --from=website /site/ /srv/\n")
MAX_LOG = 16 * 1024 * 1024


class Inconclusive(Exception):
    """The needed evidence was missing; not a measured miss."""


class Mismatch(Exception):
    """Observed behavior contradicts an explicit fixture expectation."""


def target_state(raw: str, target: str) -> str:
    """Strict, test-only join on SolveStatus digest within one build invocation."""
    if len(raw) > MAX_LOG or target not in LABELS:
        raise Inconclusive("unsupported fixture progress size or target")
    # For this fixed fixture, each complete COPY spelling occurs only once.
    # The target is independently selected on the command line; some frontend
    # versions omit the stage prefix. Never match arbitrary or partial names.
    prefix = r"(?:\[(?:linux/amd64 +)?(?:" + re.escape(target) + r" +)? *[1-9][0-9]*/[1-9][0-9]*\] +)?"
    label = re.compile(prefix + re.escape(LABELS[target]))
    vertices = {}
    decoder = json.JSONDecoder()
    pos = 0
    while pos < len(raw):
        if raw[pos].isspace():
            pos += 1
            continue
        if raw[pos] != "{":
            # Buildx can add prose diagnostics. Never log them, and never use
            # them as evidence of a Dockerfile step.
            nl = raw.find("\n", pos)
            pos = len(raw) if nl == -1 else nl + 1
            continue
        try:
            event, pos = decoder.raw_decode(raw, pos)
        except (ValueError, RecursionError):
            raise Inconclusive("malformed BuildKit JSON envelope") from None
        if not isinstance(event, dict):
            continue
        events = {k.lower(): v for k, v in event.items()}.get("vertexes")
        if events is None:
            continue
        if not isinstance(events, list):
            raise Inconclusive("unsupported BuildKit vertex envelope")
        for item in events:
            if not isinstance(item, dict):
                raise Inconclusive("unsupported BuildKit vertex record")
            v = {k.lower(): val for k, val in item.items()}
            digest = v.get("digest")
            if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise Inconclusive("unsupported or missing BuildKit vertex identity")
            state = vertices.setdefault(digest, {"labels": set(), "cached": False,
                                                 "completed": False, "blocked": False})
            name = v.get("name")
            if isinstance(name, str) and name:
                # Only keep derived classes, never log unknown/raw names.
                state["labels"].add("match" if label.fullmatch(name) else "other")
            state["cached"] |= v.get("cached") is True
            bad_flag = any(k in v and type(v[k]) is not bool for k in ("cached", "skipped"))
            state["blocked"] |= bool(v.get("error")) or v.get("skipped") is True or bad_flag
            stamp = v.get("completed")
            if stamp is not None:
                valid = isinstance(stamp, str) and bool(re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})", stamp))
                state["blocked"] |= not valid
                state["completed"] |= valid
    matches = [s for s in vertices.values() if "match" in s["labels"]]
    if len(matches) != 1 or matches[0]["labels"] != {"match"}:
        raise Inconclusive(f"{target} COPY: missing or ambiguous fixture vertex label")
    state = matches[0]
    if state["blocked"] or not state["completed"]:
        raise Inconclusive(f"{target} COPY: skipped, failed, or missing completion")
    return "cached=true + completed" if state["cached"] else "completed without cached=true"


def check_state(case: str, target: str, observed: str) -> None:
    if case in ("warm", "mtime-only", "ignored-only", "unreachable-only") and observed != "cached=true + completed":
        raise Inconclusive(f"{case}/{target}: no positive cache hit for its completed fixture COPY")
    if case == "included-edit" and observed != "completed without cached=true":
        raise Mismatch(f"{case}/{target}: fresh-content fixture COPY was reported cached")


def check_report(case: str, report: dict) -> None:
    if report["target"] != "release":
        raise Mismatch(f"{case}: wrong target in BuildWhy report")
    if case != "included-edit":
        if report["status"] != "no_observed_change" or report["findings"] or report["affected_stages"]:
            raise Mismatch(f"{case}: unexpected modeled input change")
        return
    findings = report["findings"]
    first = report["first_changes"]
    if (report["status"] != "changes_detected" or len(findings) != 1 or len(first) != 1
            or report["affected_stages"] != ["website", "release"]):
        raise Mismatch("included edit: unexpected findings, first changes or possible downstream stages")
    expected = {"op": "COPY", "line": 5, "kind": "local_inputs_changed", "stage": "website"}
    if (not all(f.get(k) == v for f in (findings[0], first[0]) for k, v in expected.items())
            or findings[0]["files"] != {"added": [], "removed": [], "changed": ["web/index.html"]}):
        raise Mismatch("included edit: expected exactly website line 5, COPY, web/index.html")


def build_context(base: Path) -> Path:
    # Restrict the test to the reviewed local scratch recipe, not any Dockerfile
    # from an application workspace. No syntax directive, RUN, image, or network source.
    files = ["Dockerfile", ".dockerignore", "web/index.html", "local/dev.txt", "docs/manual.txt"]
    ctx = base / "context"
    for rel in files:
        src = FIXTURE / rel
        if src.resolve() != src or not src.is_file() or src.stat().st_size > 65536:
            raise Mismatch("unexpected fixture path, link or size")
    for rel in files:
        dst = ctx / rel
        dst.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(FIXTURE / rel, dst)
    if ((ctx / "Dockerfile").read_text() != RECIPE
            or (ctx / ".dockerignore").read_text().strip() != "local/"):
        raise Mismatch("bundled fixture recipe changed; review test labels before building")
    return ctx


def mutate(case: str, context: Path, run_id: str) -> None:
    page = context / "web/index.html"
    if case == "baseline":
        page.write_text(f"Public BuildWhy gate {run_id}: first revision.\n", encoding="ascii")
    elif case == "mtime-only":
        info = page.stat()
        os.utime(page, ns=(info.st_atime_ns, info.st_mtime_ns - 86400 * 10**9))
        if page.stat().st_mtime_ns == info.st_mtime_ns:
            raise Mismatch("mtime control did not change the stored file timestamp")
    elif case == "ignored-only":
        (context / "local/dev.txt").write_text("Changed ignored fixture note.\n", encoding="ascii")
    elif case == "unreachable-only":
        (context / "docs/manual.txt").write_text("Changed only the unused manual stage.\n", encoding="ascii")
    elif case == "included-edit":
        # Different lengths too: do not rely on sub-second incremental file transfer.
        page.write_text(f"Public BuildWhy gate {run_id}: included page now changed.\n", encoding="ascii")
    elif case != "warm":
        raise ValueError("unknown case")


def cli(*args) -> None:
    subprocess.run([sys.executable, "-E", "-s", "-B", "-m", "buildwhy", *map(str, args)],
                   cwd=ROOT, timeout=45, check=True, stdin=subprocess.DEVNULL)


def local_docker(base: Path):
    binary = shutil.which("docker")
    if not binary:
        raise Inconclusive("Docker CLI unavailable; no live builds were run")
    # Isolate credentials/plugins/settings from the user's configured registries,
    # DOCKER_HOST, proxy settings, named builders, contexts and GitHub token.
    config = base / "docker-config"
    config.mkdir(mode=0o700)
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(base),
           "DOCKER_CONFIG": str(config), "LANG": "C.UTF-8", "BUILDX_GIT_INFO": "false",
           "BUILDX_NO_DEFAULT_ATTESTATIONS": "1"}
    docker = [binary, "--context", "default"]
    def info(*args):
        cmd = subprocess.run([*docker, *args], env=env, capture_output=True, text=True,
                             timeout=30, stdin=subprocess.DEVNULL)
        if cmd.returncode:
            raise Inconclusive("local Docker, system Buildx plugin or default builder unavailable")
        return cmd.stdout
    host = info("context", "inspect", "default", "--format", "{{.Endpoints.docker.Host}}").strip()
    if not host.startswith("unix:///"):
        raise Inconclusive("default Docker endpoint must be a local Unix socket")
    versions = info("version", "--format", "{{.Client.Version}} / {{.Server.Version}}").strip()
    plugin = info("buildx", "version").strip()
    inspect = info("buildx", "inspect", "default")
    if not re.search(r"(?m)^Driver:\s+docker\s*$", inspect) or not re.search(
            r"(?m)^\s*Status:\s+running\s*$", inspect):
        raise Inconclusive("expected an existing running default Docker-driver builder")
    # Print only version strings/allowlisted inspection fields, never daemon labels,
    # registry settings, credentials, paths or complete arbitrary command output.
    if not re.fullmatch(r"[A-Za-z0-9._+~-]+ / [A-Za-z0-9._+~-]+", versions):
        raise Inconclusive("unrecognized docker version output")
    version = re.search(r"(?:^|\s)(v?[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.+~-]*)(?:\s|$)", plugin)
    kit = re.search(r"(?im)^\s*BuildKit(?: version)?:\s+([A-Za-z0-9._+~-]+)\s*$", inspect)
    if not version:
        raise Inconclusive("unrecognized Buildx version output")
    print(f"Docker client / server: {versions}; Buildx: {version[1]}")
    print(f"Builder: default; driver: docker; status: running; BuildKit: {kit[1] if kit else 'unreported'}")
    return docker, env


def live() -> None:
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="buildwhy-gate-") as name:
        base = Path(name).resolve()
        docker, env = local_docker(base)
        ctx = build_context(base)
        run_id = uuid.uuid4().hex  # public fixture data, unique per invocation; no cache purge needed
        last = None
        for case in CASES:
            mutate(case, ctx, run_id)
            capture = base / f"{case}.before.json"
            cli("snapshot", "--context", ctx, "--target", "release", "--platform", PLATFORM, "--output", capture)
            states = {}
            for target, exported in (("website", "site/index.html"), ("release", "srv/index.html")):
                # Direct website target first: ancestors may be pruned by a cached
                # release result. Never attribute the website probe to the release solve.
                log = base / f"{case}-{target}.jsonl"
                dest = base / f"{case}-{target}.rootfs"
                with log.open("xb") as f:
                    outcome = subprocess.run([*docker, "buildx", "build", "--builder", "default",
                        "--platform", PLATFORM, "--network", "none", "--progress=rawjson",
                        "--target", target, "--output", f"type=local,dest={dest}", str(ctx)],
                        cwd=base, env=env, timeout=120, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=f)
                if outcome.returncode:
                    raise Inconclusive(f"{case}/{target}: Docker build failed (code {outcome.returncode})")
                if log.stat().st_size > MAX_LOG:
                    raise Inconclusive(f"{case}/{target}: progress exceeded trusted fixture limit")
                state = target_state(log.read_text(encoding="utf-8"), target)
                check_state(case, target, state)
                files = [p for p in dest.rglob("*") if p.is_file()]
                if (files != [dest / exported]
                        or files[0].read_bytes() != (ctx / "web/index.html").read_bytes()):
                    raise Mismatch(f"{case}/{target}: exported files or page bytes differ from the context")
                states[target] = state
            current = base / f"{case}.json"
            cli("attach-progress", capture, "--progress", base / f"{case}-release.jsonl", "--output", current)
            if last is not None:
                result = base / f"{case}.report.json"
                cli("compare", last, current, "--format", "json", "--output", result)
                r = json.loads(result.read_text())
                check_report(case, r)
                prediction = r["status"]
            else:
                prediction = "baseline capture"
            print(f"{case}: website probe COPY [{states['website']}]; release COPY [{states['release']}]; "
                  f"exports matched; BuildWhy: {prediction}", flush=True)
            last = current
        print("PASS: six cases, twelve local scratch solves, two named COPYs per case, five CLI comparisons.")
        print("The included edit changed the exported bytes; absent cached=true is not a universal miss verdict.")


if __name__ == "__main__":
    try:
        live()
    except Inconclusive as exc:
        sys.exit(f"INCONCLUSIVE: {exc}")
    except Mismatch as exc:
        sys.exit(f"FAIL: {exc}")
    except (OSError, UnicodeError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"INCONCLUSIVE: live gate could not obtain required data ({type(exc).__name__})")
