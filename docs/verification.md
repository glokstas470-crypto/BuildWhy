# Verification record · 0.1.0

## Hosted GitHub Actions

[BuildWhy checks](https://github.com/glokstas470-crypto/BuildWhy/actions/workflows/ci.yml) passed both jobs on a standard Ubuntu 24.04 runner for the 0.1.0 implementation. The test job ran 92 tests, then exercised the composite action. The live job ran Docker 28.0.4, Buildx v0.39.1 and BuildKit v0.20.2 with the default Docker driver.

The five cases produced ten real scratch builds and four CLI comparisons. Both named COPY vertices reported cached completions for the warm, mtime-only and ignored-only controls. Editing the included file changed exported bytes in both targets, and the comparison named `web/index.html` at the website stage's COPY on line 5. A completion without a cached marker is not by itself proof of a cache miss. [Open a run and select the live Buildx job](https://github.com/glokstas470-crypto/BuildWhy/actions/workflows/ci.yml).

## Local release-candidate checks

Before the hosted run, the candidate was also tested in a clean Linux checkout without a Docker daemon. The core CLI, original
85 tests, example fixture and composite action are unchanged from the initial
0.1.0 source archive. Seven additional tests exercise the new live-check
harness using deliberately synthetic observations; they are not live solves.

| Check | Observed result |
| --- | --- |
| Python 3.12.16, unittest discovery | 92 tests passed |
| Python 3.13.5, same tests | 92 tests passed |
| Static checks | Checked 21 Python files using the 3.10 grammar, indentation and whitespace; resolved relative links and image targets in 13 Markdown files; validated seven SVG/PNG assets |
| Independent black-box acceptance | Invoked the public CLI for 16 cases, including actual temp-file edits, ignore precedence, default vs keyed mode, malformed input, progress privacy and target reachability |
| Filesystem and concurrent operation | 48 parallel context captures in the scanner suite; independent CLI processes wrote the same output while a reader checked complete JSON. Includes file-swap, symlink and FIFO handling |
| Local action contract | Ran the shell used by the composite action against the actual CLI; tested all three modes. Rehearsed the adjacent-commit example on a disposable local Git repository |
| No-Docker demo | Actual report identified `web/index.html` at `website` COPY line 5; possible impact: `website`, `release`. Ignored file absent |
| Presentation | Verified the terminal transcript byte-for-byte against the shipped CLI; export is 1280 × 640 for the social preview; tested actual demo fingerprint values and static image sources, and inspected desktop and narrow-screen renderings |
| Packaging | An offline wheel built without external dependencies, installed into a fresh virtual environment; installed command compared two snapshots from outside the source tree |

A 2,401-file generated context was also exercised: one edited file was found
at its owning COPY, with the expected dependent stage. This is a functional
smoke test, not a performance benchmark or a claim about arbitrary repository sizes.
Generated test inputs and synthetic SolveStatus streams are not live-build proof.

## Limits of the local environment

The normal Docker CLI, Buildx plugin and Docker daemon socket were absent.
The public `python3 examples/demo/run.py --buildx` entry point reported that
requirement and stopped. To distinguish missing Docker from a usable alternative,
a second check downloaded the [official BuildKit v0.35.2 Linux
release](https://github.com/moby/buildkit/releases/tag/v0.35.2), verified its
published SHA-256, and attempted a rootless worker in an isolated namespace.
The sandbox refused the daemon's private Unix socket with `operation not
permitted` before the worker started. No real solve or live progress log was
produced here. The restriction was not weakened, and no hosted GitHub Actions
job was submitted. Native
macOS, Windows and Python 3.10/3.11 runtimes were not run. Linux/WSL use is
documented; Windows-native filesystem capture is intentionally unsupported.

To exercise the end-to-end container test on a Docker-enabled checkout:

```sh
docker buildx version
python3 examples/demo/run.py --buildx
```

The test uses only `FROM scratch`, does not push an image, checks exported bytes,
requires a cached vertex on the unchanged warm build, and compares the source edit.
The separate [CI release gate](live-buildx.md) runs
`python3 -B scripts/check_live_buildx.py` on a full `ubuntu-24.04` runner.
It specifies five input cases with direct COPY observations and checks the
exported bytes. A warm, mtime-only or ignored-only control cannot pass on a
cached internal vertex. The included-edit case compares one named path at
line 5 and its possible downstream stage. In this checkout the live entry
returned **INCONCLUSIVE: Docker CLI unavailable; no live builds were run**.
That local result is not a hosted failure. The GitHub Actions result is recorded above. The graphics and relative destinations were independently checked locally; visual rendering of GitHub issue and PR forms was not part of the automated gate.
