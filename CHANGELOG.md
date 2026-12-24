# Changelog

## Unreleased

- Capturing a narrow target skips unrelated build-context subtrees before file
  hashing. `COPY .` or a leading wildcard still falls back to the full scan.
  Existing context, snapshot and compare commands and the snapshot schema are unchanged.
- Extend the real Buildx gate with an edit confined to an unused stage:
  two target exports must remain unchanged, with positive cache evidence.
- [Reproduce the alternating public-CLI benchmark](scripts/bench_target_scan.py):
  run `python3 scripts/bench_target_scan.py PATH_TO_0.1.0_CHECKOUT .` on Linux or WSL.
  Its generated fixture contains a 4 KiB site and a 256 MiB unrelated sparse archive;
  each pair of before/after snapshots must be byte-identical. This measures capture,
  not Docker build speed. Results depend on the machine and context layout.

## 0.1.0

BuildWhy compares snapshots from two checkouts or builds. Start with
`python3 examples/demo/run.py`: the example changes a web file, then shows
which `COPY` read it and which downstream stage might be affected.

- **Capture:** fingerprint local inputs selected by supported `COPY` and `ADD`
  instructions, accounting for the selected ignore file. Record the target,
  platform, and explicitly supplied build arguments when relevant.
- **Compare:** show the first observed difference in each reachable stage,
  list changed input paths, and trace possible downstream effects. Text is
  intended for developers; JSON is intended for CI.
- **Build observations:** optionally attach aggregate Buildx raw-JSON progress
  counts to the snapshot captured before that build. Raw events and console
  output are not stored in the snapshot.
- **Integration:** run the Python 3.10+ standard-library CLI on POSIX or use
  the included composite GitHub Action. No Docker daemon is needed for the
  default fixture or for comparing existing snapshots.

A changed input is not a proven cache miss. BuildWhy cannot reconstruct
uncaptured sources from old logs, prove eviction, or inspect the outputs of
arbitrary `RUN` commands. See [coverage](docs/evidence.md),
[verification record](docs/verification.md), and the
[CI integration guide](docs/ci.md).
