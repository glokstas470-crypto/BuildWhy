"""BuildWhy composite-action entry. No network, install, or Docker invocation."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def line(value: str, label: str) -> str:
    if not value or not value.isprintable():
        raise ValueError(f"{label} must be nonempty single-line text without control characters")
    return value


def execute() -> int:
    env = os.environ
    if sys.version_info < (3, 10) or os.name != "posix":
        raise ValueError("requires Python 3.10+ on a POSIX runner")
    workspace = Path(line(env.get("GITHUB_WORKSPACE", ""), "GITHUB_WORKSPACE")).resolve(strict=True)
    temp = Path(line(env.get("RUNNER_TEMP", ""), "RUNNER_TEMP")).resolve(strict=True)
    outputs = Path(line(env.get("GITHUB_OUTPUT", ""), "GITHUB_OUTPUT"))
    mode = env.get("BW_MODE", "snapshot")

    def locate(value: str, label: str, directory: bool = False) -> Path:
        p = workspace / line(value, label)
        try:
            resolved = p.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ValueError(f"{label} does not exist or is not accessible") from None
        if not (resolved.is_relative_to(workspace) or resolved.is_relative_to(temp)):
            raise ValueError(f"{label} must be in the workspace or runner temp directory")
        if not (p.is_dir() if directory else p.is_file()):
            raise ValueError(f"{label} is not the expected file type")
        return p

    if mode == "snapshot":
        ctx = locate(env.get("BW_CONTEXT", "."), "context", directory=True)
        if temp.is_relative_to(ctx.resolve()):
            raise ValueError("runner temp directory must be outside the build context")
        df = Path(line(env.get("BW_DOCKERFILE", "Dockerfile"), "dockerfile"))
        if df.is_absolute() or ".." in df.parts:
            raise ValueError("dockerfile must be a path relative to and inside the context")
        args = ["snapshot", "--context", str(ctx), "--dockerfile", str(df)]
        for flag in ("target", "platform"):
            value = env.get("BW_" + flag.upper(), "")
            if value:
                args.append(f"--{flag}={line(value, flag)}")
        for flag in ("progress", "key-file"):
            value = env.get("BW_" + flag.upper().replace("-", "_"), "")
            if value:
                path = locate(value, flag)
                if path.resolve().is_relative_to(ctx.resolve()):
                    raise ValueError(f"{flag} must be outside the build context")
                args += ["--" + flag, str(path)]
        for arg in env.get("BW_BUILD_ARGS", "").split("\n"):
            if arg:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", arg) or not arg.isprintable():
                    raise ValueError("each build-args line must be explicit NAME=value, with no control characters")
                args += ["--build-arg", arg]
        filename = "snapshot.json"
    elif mode == "attach-progress":
        before = locate(env.get("BW_SNAPSHOT", ""), "snapshot")
        progress = locate(env.get("BW_PROGRESS", ""), "progress")
        if not progress.resolve().is_relative_to(temp):
            raise ValueError("attach-progress expects a private progress file under runner temp")
        args = ["attach-progress", str(before), "--progress", str(progress)]
        filename = "snapshot.json"
    elif mode == "compare":
        fmt = env.get("BW_FORMAT", "text")
        if fmt not in ("text", "json"):
            raise ValueError("format must be text or json")
        old = locate(env.get("BW_OLD", ""), "old")
        new = locate(env.get("BW_NEW", ""), "new")
        args = ["compare", str(old), str(new), "--format", fmt]
        filename = "report." + ("txt" if fmt == "text" else "json")
    else:
        raise ValueError("mode must be snapshot, attach-progress or compare")

    os.umask(0o077)
    # Fresh private directory per step. Nothing is placed in GITHUB_WORKSPACE.
    path = Path(tempfile.mkdtemp(prefix="buildwhy-", dir=temp)) / filename
    line(str(path), "output path")
    # -E/-s ignore PYTHON* settings and the user site; the only project on
    # the module search path is this trusted action, not the context being read.
    # Suppress program output: arbitrary filenames must never become runner commands.
    result = subprocess.run(
        [sys.executable, "-E", "-s", "-B", "-m", "buildwhy", *args, "--output", str(path)],
        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={"LANG": "C.UTF-8"},
    )
    if result.returncode != 0 or not path.is_file():
        raise ValueError(f"CLI {mode} failed; run the same CLI command locally for detailed diagnostics")
    with outputs.open("a", encoding="utf-8") as f:
        f.write(f"path={path}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(execute())
    except ValueError as exc:
        print(f"BuildWhy: {exc}", file=sys.stderr)
        sys.exit(2)
    except (OSError, RuntimeError):
        print("BuildWhy: unable to access a required runner path or execute the CLI", file=sys.stderr)
        sys.exit(2)
