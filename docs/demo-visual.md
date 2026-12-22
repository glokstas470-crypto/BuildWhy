# Read the demo capture

One file in the final image’s dependency chain changed: `web/index.html`. The fixture’s `website` stage copies it at Dockerfile line 5. The `release` stage copies from `website`, so it may also be affected. A second edit to `local/dev.txt` is ignored; it does not appear in the report.

![Actual BuildWhy comparison. The website stage's COPY at line 5 sees a change in web/index.html; website and release may be affected. No cache miss was verified.](assets/demo-terminal.png)

[Read or copy the unwrapped terminal transcript](assets/demo-transcript.txt) · [View the fixture Dockerfile](../examples/demo/context/Dockerfile) · [Compare with real Buildx progress](ci.md#capture-observed-progress-if-available)

**What’s real here:** the command and its full output came from running BuildWhy on two local snapshots produced by the shipped fixture. The terminal wraps long lines for display. Colors, the headline and the caption are editorial, not CLI features. No Docker build ran for this visual and no cache hit, cache miss, or eviction was measured.

## Reproduce the command

Starting in the repository root, on Linux, macOS or WSL with Python 3.10+:

```sh
root=$(pwd -P)
work=$(mktemp -d)
python3 examples/demo/run.py --output-dir "$work/snapshots"
(
  cd "$work/snapshots" || exit 1
  # Resolve this source checkout without installing a package.
  export PYTHONPATH="$root" PYTHONDONTWRITEBYTECODE=1
  python3 -m buildwhy compare baseline.json edited.json
)
```

The demo makes its own temporary copy of the context. The two retained snapshots and reports are in `$work/snapshots`; the command shown on the card runs from that directory. The simple `$` at its start is a shell-prompt marker, not part of the command.

## Verify or regenerate the artwork

Run `python3 scripts/render_demo.py --check` from the repository root. This regenerates the fixture in a temporary directory, requires the demo’s saved report to match a fresh public CLI comparison byte for byte, then checks the captured command and stdout against the committed text. The check uses only the Python standard library.

To redraw the PNG, run `python3 scripts/render_demo.py` with [Pillow](https://python-pillow.org/) available in your **development** Python environment. This rewrites only the PNG and transcript. The renderer looks for local Space Grotesk Bold, Inter Regular and DM Mono Regular; when unavailable it tries DejaVu Sans / Sans Mono. To specify local font files, set `BUILDWHY_TITLE_FONT`, `BUILDWHY_BODY_FONT` and `BUILDWHY_MONO_FONT` respectively. Different fonts or rasterizers can change the pixels, but never the captured command output. The named Google Fonts families are distributed under the SIL Open Font License; use licensed local copies. No font binaries are bundled or installed by BuildWhy.
