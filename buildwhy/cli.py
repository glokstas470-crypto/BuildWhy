"""The local-only BuildWhy command-line entry point."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from . import __version__
from .compare import compare_snapshots, format_report, validate_snapshot
from .context import read_context_file, scan_context, select_sources
from .dockerfile import parse_dockerfile
from .progress import parse_progress

MAX_SNAPSHOT = 64 * 1024 * 1024
MAX_PROGRESS = 256 * 1024 * 1024
ARG = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")


def _json(value, *, limit=None):
    encoder = json.JSONEncoder(indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False)
    out = io.BytesIO()
    for chunk in encoder.iterencode(value):
        encoded = chunk.encode("ascii")
        if limit is not None and out.tell() + len(encoded) + 1 > limit:
            raise ValueError("Snapshot exceeds 64 MiB; narrow the context or add ignore rules.")
        out.write(encoded)
    out.write(b"\n")
    return out.getvalue()


def _pairs(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError("Invalid JSON: duplicate object key.")
        obj[k] = v
    return obj


@contextmanager
def _input(path, limit):
    """Reject special files and a symlink at the last component; bound reads."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    if Path(path).is_symlink():
        raise ValueError("Input cannot be a symlink.")
    with os.fdopen(os.open(path, flags), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Input must be an ordinary file within the size limit.")
        yield f


def _snapshot_input(path):
    with _input(path, MAX_SNAPSHOT) as f:
        raw = f.read(MAX_SNAPSHOT + 1)
    if len(raw) > MAX_SNAPSHOT:
        raise ValueError("Snapshot exceeds the size limit.")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)


def _progress_input(path):
    with _input(path, MAX_PROGRESS) as f:
        with io.TextIOWrapper(f, encoding="utf-8", errors="strict") as stream:
            return parse_progress(stream)


def _outside(path, root, message):
    # Check both the lexical and resolved forms (e.g. context/link -> outside).
    p = Path(path)
    if (Path(os.path.abspath(p)).is_relative_to(root)
            or p.resolve().is_relative_to(root.resolve())):
        raise ValueError(message)


def _output(path, data, protected=()):
    if path is None:
        sys.stdout.buffer.write(data)
        return
    dest = Path(path)
    if dest.is_symlink() or (dest.exists() and not dest.is_file()):
        raise ValueError("Output must be an ordinary file, not a link or special file.")
    for item in protected:
        if item is not None and (dest.resolve() == Path(item).resolve() or
                                 (dest.exists() and os.path.samefile(dest, item))):
            raise ValueError("Output may not overwrite an input.")
    # Same-directory rename is atomic and keeps private 0600 permissions.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".buildwhy-",
                                         delete=False) as f:
            tmp = f.name
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


class Fingerprints:
    def __init__(self, key_file):
        self.key = None
        self.domain = "sha256-v1"
        if key_file is not None:
            with _input(key_file, 65536) as f:
                self.key = f.read(65537)
            if not 32 <= len(self.key) <= 65536:
                raise ValueError("Fingerprint key must contain 32 to 65536 bytes.")
            self.domain = "hmac-sha256-v1:" + hmac.new(
                self.key, b"buildwhy:key-id:v1", "sha256").hexdigest()

    def seal(self, label, hexdigest):
        if self.key is None or not hexdigest:
            return hexdigest
        return hmac.new(self.key, b"buildwhy:" + label + b":v1\0" +
                        bytes.fromhex(hexdigest), "sha256").hexdigest()

    def parameter(self, value):
        return self.seal(b"param", hashlib.sha256(
            b"buildwhy:parameter:v1\0" + value.encode("utf-8")).hexdigest())


def _capture(args):
    root = Path(os.path.abspath(args.context))
    out = Path(args.output)
    _outside(out, root, "Write the snapshot outside the build context.")
    for path in [args.progress, args.key_file]:
        if path is not None:
            _outside(path, root, "Keep progress logs and fingerprint keys outside the build context.")
    fp = Fingerprints(args.key_file)
    params = {}
    for item in args.build_arg:
        name, sep, value = item.partition("=")
        if not ARG.fullmatch(name) or "arg:" + name in params:
            raise ValueError("Build argument names must be valid, unique identifiers.")
        if not sep:
            if name not in os.environ:
                raise ValueError("A named build argument has no environment value.")
            value = os.environ[name]
        params["arg:" + name] = fp.parameter(value)
    if args.platform is not None:
        params["platform"] = fp.parameter(args.platform)
    dockerfile = Path(args.dockerfile)
    raw = read_context_file(root, dockerfile)
    model = parse_dockerfile(raw.decode("utf-8-sig"))
    stages = model["stages"]
    if not stages:
        raise ValueError("No supported build stages found in the Dockerfile.")
    if len(stages) > 512 or sum(len(stage["instructions"]) for stage in stages) > 25_000:
        raise ValueError("The Dockerfile exceeds the supported number of stages or instructions.")
    target = args.target.lower() if args.target is not None else stages[-1]["id"]
    if target not in {stage["id"] for stage in stages}:
        raise ValueError("Target stage does not exist in this Dockerfile.")
    # Preserve the structural graph but never publish matched path names for an
    # independent branch. Walk known backwards edges; unsupported inputs are opaque.
    reachable = {target}
    for stage in reversed(stages):
        if stage["id"] in reachable:
            if stage["base_stage"] is not None:
                reachable.add(stage["base_stage"])
            for step in stage["instructions"]:
                reachable.update(step["deps"])
    sources_to_scan = (source for stage in stages if stage["id"] in reachable
                       for step in stage["instructions"] for source in step["sources"])
    paths, warnings, ignore_digest = scan_context(root, dockerfile, sources=sources_to_scan)
    if read_context_file(root, dockerfile) != raw:
        raise ValueError("Dockerfile changed during capture. Retry with a quiescent checkout.")
    warnings = set(warnings) | set(model["warnings"])
    # Only matched relative paths survive in the snapshot; do not retain selectors.
    paths = {p: fp.seal(b"entry", digest) for p, digest in paths.items()}
    matched = {}
    total_inputs = 0
    for stage in stages:
        for step in stage["instructions"]:
            sources, excludes = step["sources"], step["excludes"]
            selector = (tuple(sources), tuple(excludes))
            if stage["id"] not in reachable or not sources:
                inputs = {}
            elif selector in matched:
                inputs = matched[selector]
            else:
                inputs = select_sources(paths, sources, excludes)
                if len(matched) < 256:
                    matched[selector] = inputs
            total_inputs += len(inputs)
            if total_inputs > 1_000_000:
                raise ValueError("Too many selected path entries; narrow the context or add ignore rules.")
            if stage["id"] in reachable and sources and not inputs:
                warnings.add("A local source selection has no recorded entries; check patterns, ignores and empty directories.")
            step["inputs"] = inputs
            step["sources"], step["excludes"] = [], []
            step["digest"] = fp.seal(b"recipe", step["digest"])
    snapshot = {"schema_version": 1, "fingerprint_domain": fp.domain,
                "stages": stages, "parameters": params,
                "ignore_digest": fp.seal(b"ignore", ignore_digest),
                "warnings": sorted(warnings), "target": target,
                "progress": _progress_input(args.progress) if args.progress is not None else None}
    validate_snapshot(snapshot)
    data = _json(snapshot, limit=MAX_SNAPSHOT)
    _output(out, data, [args.progress, args.key_file])


def _parser():
    p = argparse.ArgumentParser(prog="buildwhy", description=(
        "Find input changes that could explain a Docker build cache miss, without running Docker."))
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("snapshot", help="capture a stable local build context")
    s.add_argument("--context", default=".", help="local context root (default: .)")
    s.add_argument("--dockerfile", default="Dockerfile", help="Dockerfile relative to context")
    s.add_argument("--output", required=True, help="snapshot JSON file OUTSIDE the context")
    s.add_argument("--target", help="build stage alias; default: final stage")
    s.add_argument("--platform", help="platform setting used for this build")
    s.add_argument("--build-arg", action="append", default=[], metavar="NAME[=VALUE]",
                   help="record a public build arg; NAME alone reads that one environment variable")
    s.add_argument("--key-file", help="optional external random key (>=32 bytes); use the same key for both captures")
    s.add_argument("--progress", help="optional external buildx rawjson log from this same checkout")
    c = sub.add_parser("compare", help="compare two captured snapshots without needing the source")
    c.add_argument("old")
    c.add_argument("new")
    c.add_argument("--format", choices=["text", "json"], default="text")
    c.add_argument("--output", help="write report to a file instead of stdout")
    a = sub.add_parser("attach-progress", help="bind rawjson statistics to a pre-build snapshot without rescanning")
    a.add_argument("snapshot")
    a.add_argument("--progress", required=True, help="rawjson events from exactly this build")
    a.add_argument("--output", required=True, help="new enriched snapshot file (distinct from inputs)")
    return p


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            _capture(args)
        elif args.command == "compare":
            report = compare_snapshots(_snapshot_input(args.old), _snapshot_input(args.new))
            data = _json(report) if args.format == "json" else (
                format_report(report).rstrip() + "\n").encode("utf-8")
            _output(args.output, data, [args.old, args.new])
        else:
            snapshot = _snapshot_input(args.snapshot)
            validate_snapshot(snapshot)
            snapshot["progress"] = _progress_input(args.progress)
            data = _json(snapshot, limit=MAX_SNAPSHOT)
            _output(args.output, data, [args.snapshot, args.progress])
    except BrokenPipeError:
        return 0
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        print("buildwhy: invalid encoding, JSON, or nesting depth", file=sys.stderr)
        return 2
    except RuntimeError:
        print("buildwhy: unable to resolve a path (check for symlink loops)", file=sys.stderr)
        return 2
    except OSError as exc:
        print("buildwhy: file operation failed; check the path, type and permissions"
              + (f" (errno {exc.errno})" if exc.errno is not None else ""), file=sys.stderr)
        return 2
    except ValueError as exc:
        print("buildwhy: " + str(exc), file=sys.stderr)
        return 2
    return 0
