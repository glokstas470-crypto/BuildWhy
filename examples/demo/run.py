"""Two-revision BuildWhy demo. Pass --buildx to also build the offline fixture."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REVISED = "<h1>BuildWhy demo, revision 2</h1>\n"


def run(buildx: bool, dest: Path | None) -> Path:
    os.umask(0o077)
    if buildx:
        if not shutil.which("docker"):
            raise ValueError("--buildx needs Docker with the Buildx plugin and a running builder")
        subprocess.run(["docker", "buildx", "version"], check=True)
    if dest is None:
        dest = Path(tempfile.mkdtemp(prefix="buildwhy-demo-"))
    else:
        dest = dest.absolute()
        if dest.resolve().is_relative_to(HERE / "context"):
            raise ValueError("--output-dir must be outside the example context")
        # Never overwrite an existing example/report.
        dest.mkdir(mode=0o700, parents=False, exist_ok=False)

    def cli(*args: str | Path) -> None:
        subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-m", "buildwhy", *map(str, args)],
            cwd=ROOT, check=True,
        )

    with tempfile.TemporaryDirectory(prefix="buildwhy-inputs-") as scratch:
        scratchdir = Path(scratch).resolve()
        ctx = scratchdir / "context"
        shutil.copytree(HERE / "context", ctx)

        def snapshot(name: str) -> None:
            out = dest / f"{name}.json"
            preliminary = scratchdir / f"{name}.before-build.json" if buildx else out
            cli("snapshot", "--context", ctx, "--target", "release", "--output", preliminary)
            if buildx:
                progress = scratchdir / f"{name}.jsonl"
                export = scratchdir / f"{name}.rootfs"
                with progress.open("wb") as f:
                    result = subprocess.run(
                        ["docker", "buildx", "build", "--target", "release", "--progress=rawjson",
                         "--output", f"type=local,dest={export}", str(ctx)],
                        stdout=subprocess.DEVNULL, stderr=f,
                    )
                if result.returncode:
                    raise ValueError(f"Docker build '{name}' failed (exit {result.returncode}); "
                                     "check docker buildx ls and build the example context directly")
                if (export / "srv" / "index.html").read_bytes() != (ctx / "web" / "index.html").read_bytes():
                    raise ValueError("exported image did not contain the expected page revision")
                cli("attach-progress", preliminary, "--progress", progress, "--output", out)
                evidence = json.loads(out.read_text(encoding="utf-8"))["progress"]
                if evidence["vertices"] < 1:
                    raise ValueError(f"build '{name}' reported no recognizable BuildKit vertices")
                if name == "warm" and evidence["cached"] < 1:
                    raise ValueError("no cached vertex reported for the unchanged warm build; "
                                     "use the same cache-enabled builder for all three builds")

        snapshot("baseline")
        if buildx:
            snapshot("warm")
        (ctx / "web" / "index.html").write_text(REVISED, encoding="utf-8")
        (ctx / "local" / "dev.txt").write_text("changed but still ignored\n", encoding="utf-8")
        snapshot("edited")
    old, new = dest / "baseline.json", dest / "edited.json"
    cli("compare", old, new, "--output", dest / "report.txt")
    cli("compare", old, new, "--format", "json", "--output", dest / "report.json")
    report = (dest / "report.txt").read_text(encoding="utf-8")
    json.loads((dest / "report.json").read_text(encoding="utf-8"))
    if "web/index.html" not in report or "local/dev.txt" in report:
        raise ValueError("unexpected result: expected the copied page, not the ignored note")
    if buildx:
        unchanged = dest / "baseline-vs-warm.json"
        cli("compare", old, dest / "warm.json", "--format", "json", "--output", unchanged)
        if json.loads(unchanged.read_text(encoding="utf-8"))["status"] != "no_observed_change":
            raise ValueError("unexpected input changes between baseline and unchanged warm build")
        cli("compare", dest / "warm.json", new, "--output", dest / "warm-vs-edited.txt")
    print(report.rstrip())
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--buildx", action="store_true", help="run real cold/eligible, warm and edited builds")
    parser.add_argument("--output-dir", type=Path, help="new directory for the two snapshots and reports")
    args = parser.parse_args()
    try:
        output = run(args.buildx, args.output_dir)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Demo failed: {exc}\n")
    print(f"Saved private results in {output}")


if __name__ == "__main__":
    main()
