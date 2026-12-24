"""Compare two trusted checkouts' actual snapshot CLIs on a throwaway monorepo."""
from __future__ import annotations

import argparse
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path, help="trusted baseline BuildWhy checkout")
    parser.add_argument("after", type=Path, help="trusted candidate checkout")
    args = parser.parse_args()
    roots = [args.before.resolve(), args.after.resolve()]
    times = [[], []]
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp).resolve()
        c = t / "context"
        (c / "web").mkdir(parents=True)
        (c / "artifacts").mkdir()
        (c / "Dockerfile").write_text("FROM scratch AS docs\nCOPY artifacts/ /docs/\n"
                                      "FROM scratch AS site\nCOPY web/ /site/\n", encoding="ascii")
        (c / "web/index.html").write_bytes(b"X" * 4096)
        with (c / "artifacts/archive.bin").open("wb") as f:
            f.truncate(256 * 1024 * 1024)  # sparse; read bytes are real logical input
        for run in range(8):
            for i in ([0, 1] if run % 2 == 0 else [1, 0]):
                dest = t / f"capture-{i}.json"
                start = perf_counter()
                subprocess.run([sys.executable, "-E", "-s", "-B", "-m", "buildwhy", "snapshot",
                                "--context", str(c), "--target", "site", "--output", str(dest)],
                               cwd=roots[i], stdin=subprocess.DEVNULL, timeout=90, check=True)
                elapsed = perf_counter() - start
                if run:
                    times[i].append(elapsed)
            if (t / "capture-0.json").read_bytes() != (t / "capture-1.json").read_bytes():
                raise RuntimeError("captures differ for benchmark fixture")
    print("Warm-up excluded; seven alternating measurements via the public CLI.")
    print(f"Baseline median: {median(times[0]):.4f} s; candidate: {median(times[1]):.4f} s; "
          f"speed ratio: {median(times[0]) / median(times[1]):.2f}x. Snapshots identical.")


if __name__ == "__main__":
    main()
