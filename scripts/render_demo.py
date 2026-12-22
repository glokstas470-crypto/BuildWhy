"""Capture the public fixture; render its real stdout as a GitHub-friendly still.

Usage: python3 scripts/render_demo.py [--check]
--check verifies the transcript without installing Pillow or any fonts.
See docs/demo-visual.md for typography and reproduction instructions.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import textwrap

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "docs" / "assets"
COMMAND = ["python3", "-m", "buildwhy", "compare", "baseline.json", "edited.json"]
TRANSCRIPT = ASSETS / "demo-transcript.txt"
PNG = ASSETS / "demo-terminal.png"


def capture() -> str:
    """Generate snapshots with the shipped demo, then invoke the public CLI."""
    with tempfile.TemporaryDirectory(prefix="buildwhy-visual-") as tmp:
        snapshots = Path(tmp).resolve() / "snapshots"
        # The demo owns a fresh output path. Its status line includes a temporary
        # absolute path and is not part of the subsequent compare invocation.
        subprocess.run(
            ["python3", "-B", "examples/demo/run.py", "--output-dir", str(snapshots)],
            cwd=ROOT, check=True, stdout=subprocess.DEVNULL,
        )
        # Expose only this checkout on PYTHONPATH, not an installed namesake.
        result = subprocess.run(
            COMMAND, cwd=snapshots, check=True, capture_output=True,
            env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1",
                 "PYTHONNOUSERSITE": "1"},
        )
        if result.stderr or result.stdout != (snapshots / "report.txt").read_bytes():
            raise ValueError("compare output differs from the live demo report")
        report = result.stdout.decode("utf-8")
        if str(snapshots) in report or str(ROOT) in report:
            raise ValueError("unexpected absolute path; inspect the public CLI output")
        expected = ('"web/index.html"', '"website": COPY at line 5',
                    'Potentially affected stages: "website", "release"')
        if not all(part in report for part in expected) or "local/dev.txt" in report:
            raise ValueError("demo behavior changed; review the visual annotations")
        return "$ " + shlex.join(COMMAND) + "\n" + report


def render(transcript: str) -> None:
    # Presentation-only dependency. Neither the CLI nor capture()/--check use Pillow.
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        raise SystemExit("Rendering the PNG requires Pillow. --check does not.")
    scale, width = 2, 840
    base = Path("/usr/share/fonts/truetype")
    font_files = {
        "title": ("BUILDWHY_TITLE_FONT", base / "artifacts/space-grotesk/SpaceGrotesk_700Bold.ttf",
                  "DejaVuSans-Bold.ttf"),
        "sans": ("BUILDWHY_BODY_FONT", base / "artifacts/inter/Inter_400Regular.ttf", "DejaVuSans.ttf"),
        "mono": ("BUILDWHY_MONO_FONT", base / "artifacts/dm-mono/DMMono_400Regular.ttf", "DejaVuSansMono.ttf"),
    }
    def font(family: str, px: float):
        env, preferred, fallback = font_files[family]
        path = os.environ.get(env) or (str(preferred) if preferred.exists() else fallback)
        try:
            return ImageFont.truetype(path, round(px * scale))
        except OSError as error:
            raise SystemExit(f"Install the requested local font or point {env} to a TTF/OTF file.") from error
    faces = {
        "title": font("title", 42), "ui": font("sans", 17),
        "label": font("mono", 13), "foot": font("mono", 14), "cmd": font("mono", 20),
    }
    # Wrap only for visual presentation. Original line starts, order and spelling
    # are unmodified. The companion .txt is the exact unwrapped transcript.
    glyph = faces["cmd"].getlength("0") / scale
    cols = int((width - 100) / glyph)
    lines = transcript.splitlines()
    rows = []
    for i, raw in enumerate(lines):
        for chunk in textwrap.wrap(raw, width=cols, replace_whitespace=False,
                                   break_long_words=True, break_on_hyphens=False) or [""]:
            rows.append((i, chunk))
    # One evidence panel: subtitle and interpretation sit outside the dark literal terminal.
    gutter, left = 24, 50
    top, bar, first, dy = 154, 49, 232, 31
    extra_after_prompt = 19
    bottom = first + (len(rows) - 1) * dy + extra_after_prompt + 34
    height = bottom + 52
    bg, line = "#F3F2E9", "#CDD3C8"
    panel, darker, rule = "#172A25", "#14241F", "#3D5147"
    ink, dim = "#182C24", "#46574B"
    white, soft, mint, amber = "#F2F4EB", "#D7E1D7", "#A4E7BD", "#F3C67A"
    im = Image.new("RGB", (width * scale, height * scale), bg)
    d = ImageDraw.Draw(im)

    def paint(x: float, y: float, value: str, face: str, color: str, anchor="lm"):
        d.text((round(x*scale), round(y*scale)), value, font=faces[face], fill=color, anchor=anchor)
    def box(x1,y1,x2,y2,fill,r=0):
        d.rounded_rectangle(tuple(round(v*scale) for v in (x1,y1,x2,y2)), radius=r*scale,fill=fill)
    def stroke(x1,y1,x2,y2,fill,w=1):
        d.line(tuple(round(v*scale) for v in (x1,y1,x2,y2)), fill=fill,width=round(w*scale))

    # Editorial header, deliberately outside of the terminal.
    box(26,24,36,34,"#397555",2)
    paint(46,30,"BUILDWHY   /   FIXTURE 01","label",dim)
    paint(width-26,30,"LOCAL SNAPSHOTS","label",dim,"rm")
    stroke(26,50,width-26,50,line)
    paint(25,86,"One copied file changed.","title",ink)
    paint(27,126,"The website stage reads it. The release stage consumes that stage’s output.","ui",dim)

    # A clean, flat terminal frame with a visible distinction between labels and actual stdout.
    box(gutter,top,width-gutter,bottom,panel,13)
    box(gutter,top,width-gutter,top+bar,darker,13)
    box(gutter,top+bar-14,width-gutter,top+bar,darker)
    stroke(gutter,top+bar,width-gutter,top+bar,rule)
    stroke(50,top+19,56,top+25,mint,2)
    stroke(56,top+25,50,top+31,mint,2)
    stroke(61,top+31,71,top+31,mint,2)
    paint(83,top+25,"Terminal","ui",white)
    paint(width-49,top+25,"CAPTURED OUTPUT","label",mint,"rm")

    prompt_rows = sum(i == 0 for i, _ in rows)
    if prompt_rows:
        divider_y = first + (prompt_rows - 1) * dy + 23
        stroke(left,divider_y,width-left,divider_y,rule)
    for n, (i, value) in enumerate(rows):
        y = first + n * dy + (extra_after_prompt if i else 0)
        color = mint if i == 0 else soft
        if '"web/index.html"' in value:
            # A typographic highlight only; the CLI itself does not emit these colors.
            x = left - 9
            box(x,y-14,width-left+7,y+15,"#2D3B2C",4)
            box(x,y-12,x+3,y+13,amber,2)
            color = amber
        elif value.startswith("Potentially affected stages:"):
            color = mint
        elif value.startswith("BuildWhy |"):
            color = white
        paint(left,y,value,"cmd",color)
        assert faces["cmd"].getlength(value) <= (width-left*2)*scale
    paint(26,bottom+27,"SYNTHETIC FIXTURE","foot",dim)
    paint(width-26,bottom+27,"NO BUILDKIT LOG ATTACHED","foot",dim,"rm")
    im.save(PNG, format="PNG", optimize=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare checked-in transcript to live CLI output")
    args = parser.parse_args()
    text = capture()
    if args.check:
        if not TRANSCRIPT.exists() or TRANSCRIPT.read_bytes() != text.encode("utf-8"):
            parser.exit(1, "Captured transcript has changed. Regenerate and review the visual.\n")
        print("Verified: transcript is byte-identical to the real comparison and its command.")
    else:
        ASSETS.mkdir(exist_ok=True)
        render(text)
        TRANSCRIPT.write_bytes(text.encode("utf-8"))
        print("Wrote docs/assets/demo-terminal.png and docs/assets/demo-transcript.txt")


if __name__ == "__main__":
    main()
