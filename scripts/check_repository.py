"""Check the docs and illustrations in this checkout, offline.

Checks this repository's inline/reference Markdown and HTML link conventions,
ATX heading anchors, and the deliberately static SVG subset used in its docs.
Not a general-purpose Markdown parser or a sanitizer for untrusted uploads.
"""
from __future__ import annotations

from html import unescape
from html.parser import HTMLParser
import math
from pathlib import Path
import re
import struct
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
import zlib


ROOT = Path(__file__).resolve().parents[1]
SKIP = {".git", ".venv", "venv", "build", "dist", "node_modules", "__pycache__"}
SVG = "{http://www.w3.org/2000/svg}"
XLINK = "{http://www.w3.org/1999/xlink}href"
TAGS = set(("svg title desc defs g path rect circle ellipse line polyline polygon text tspan "
            "linearGradient radialGradient stop clipPath mask pattern marker use style").split())
ID = r"[A-Za-z_][\w.:-]*"
RESOURCE = re.compile(r"""url\(\s*(['"]?)#(""" + ID + r""")\1\s*\)""", re.I)
INLINE = re.compile(r"""(!?)\[([^\]\n]*)\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+["'][^\n]*?["'])?\s*\)""")
REFERENCE = re.compile(r"""^\s*\[([^\]]+)\]:\s*(?:<([^>]+)>|(\S+))""", re.M)


def prose(text):
    lines = []
    fence = ""
    for line in text.splitlines():
        m = re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if m and m[1].startswith(fence) and not m[2].strip():
                fence = ""
        elif m:
            fence = m[1]
        else:
            lines.append(line)
    return "\n".join(lines)


class HTMLRefs(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        for key in (("id", "name") if tag == "a" else ("id",)):
            if attrs.get(key):
                self.ids.add(attrs[key])
        if tag == "a" and attrs.get("href"):
            self.links.append((attrs["href"], False, ""))
        if tag == "img":
            self.links.append((attrs.get("src") or "", True, attrs.get("alt") or ""))
        if tag in {"img", "source"} and attrs.get("srcset"):
            for item in attrs["srcset"].split(","):
                words = item.strip().split()
                if words:
                    self.links.append((words[0], True, "alternative source"))


def markdown(text):
    text = prose(text)
    # Avoid interpreting literal markup inside inline examples as a real link.
    without_code = re.sub(r"(`+).*?\1", "", text)
    html = HTMLRefs()
    html.feed(without_code)
    links = list(html.links)
    anchors = set(html.ids)
    heading_anchors = set()
    for title in re.findall(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", text, re.M):
        plain = re.sub(r"!?\[([^\]]+)\]\([^)]+\)", r"\1", title)
        plain = unescape(re.sub(r"<[^>]+>", "", plain))
        slug = re.sub(r"[^\w -]", "", plain.lower()).replace(" ", "-")
        candidate, count = slug, 0
        while candidate in heading_anchors:
            count += 1
            candidate = f"{slug}-{count}"
        heading_anchors.add(candidate)
        anchors.add(candidate)
    for m in INLINE.finditer(without_code):
        links.append((m[3] or m[4], bool(m[1]), m[2]))
    refs = {m[1].casefold(): m[2] or m[3] for m in REFERENCE.finditer(without_code)}
    for url in refs.values():
        links.append((url, False, ""))
    for match in re.finditer(r"!\[([^\]]*)\]\[([^\]]*)\]", without_code):
        links.append((refs.get((match[2] or match[1]).casefold(), ""), True, match[1]))
    return links, anchors


def check_svg(path):
    raw = path.read_bytes()
    if len(raw) > 1024 * 1024:
        raise ValueError("unexpectedly large SVG (>1 MiB)")
    text = raw.decode("utf-8-sig")
    text = re.sub(r"^\s*<\?xml\s+[^?]*\?>", "", text, count=1)
    if "<?" in text or re.search(r"<!\s*(?:ENTITY|DOCTYPE)", text, re.I):
        raise ValueError("processing instructions and DTDs are not allowed")
    root = ET.fromstring(text)
    if root.tag != SVG + "svg":
        raise ValueError("expected an SVG document")
    box = [float(x) for x in re.split(r"[\s,]+", root.get("viewBox", "").strip()) if x]
    if len(box) != 4 or not all(map(math.isfinite, box)) or min(box[2:]) <= 0:
        raise ValueError("expected a nonempty scalable viewBox")
    ids, refs = set(), set()
    for el in root.iter():
        if not el.tag.startswith(SVG) or el.tag[len(SVG):] not in TAGS:
            raise ValueError(f"element outside static SVG profile: {el.tag}")
        if "id" in el.attrib:
            key = el.attrib["id"]
            if not re.fullmatch(ID, key) or key in ids:
                raise ValueError("invalid or duplicated SVG id")
            ids.add(key)
        for attr, value in el.attrib.items():
            name = attr.rsplit("}", 1)[-1].lower()
            if name.startswith("on") or name in {"src", "base"}:
                raise ValueError("active or external-resource attribute")
            if name == "href":
                if attr not in {"href", XLINK} or not value.startswith("#"):
                    raise ValueError("only local SVG fragment references are allowed")
                refs.add(value[1:])
            if name in {"aria-labelledby", "aria-describedby"}:
                refs.update(value.split())
        for item in [*el.attrib.values(), el.text if el.tag == SVG + "style" else ""]:
            css = item or ""
            refs.update(m[2] for m in RESOURCE.finditer(css))
            rest = RESOURCE.sub("", css)
            if re.search(r"url\s*\(|@(?!media\b)|javascript:|data:|https?:|file:|\\", rest, re.I):
                raise ValueError("external or unsupported SVG resource/style")
    if refs - ids:
        raise ValueError("broken SVG fragment: " + ", ".join(sorted(refs - ids)))


def check_png(path):
    """Check header, dimensions, chunk boundaries/CRCs and completeness."""
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("unexpectedly large PNG (>8 MiB)")
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("invalid PNG signature")
    pos, kinds = 8, []
    while pos + 12 <= len(data):
        size = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4:pos + 8]
        end = pos + 8 + size
        if end + 4 > len(data) or zlib.crc32(data[pos + 4:end]) != int.from_bytes(data[end:end + 4], "big"):
            raise ValueError("truncated PNG or invalid CRC")
        if not kinds and (kind != b"IHDR" or size != 13 or min(struct.unpack_from(">II", data, pos + 8)) == 0):
            raise ValueError("invalid PNG header")
        kinds.append(kind)
        pos = end + 4
        if kind == b"IEND":
            if size or pos != len(data):
                raise ValueError("invalid PNG end marker")
            break
    if not kinds or kinds[-1] != b"IEND" or b"IDAT" not in kinds:
        raise ValueError("incomplete PNG")


def check(root):
    errors = []
    paths = []
    for p in sorted(root.rglob("*")):
        if SKIP.intersection(p.relative_to(root).parts):
            continue
        if p.is_symlink():
            errors.append(f"{p.relative_to(root)}: symlinks are not supported by this repository check")
            continue
        paths.append(p)
    docs = {}
    for p in paths:
        if p.is_file() and p.suffix == ".md":
            if p.stat().st_size > 2 * 1024 * 1024:
                errors.append(f"{p.relative_to(root)}: unexpectedly large Markdown file")
            else:
                docs[p] = markdown(p.read_text(encoding="utf-8"))
    arts = [p for p in paths if p.is_file() and p.suffix.lower() in {".svg", ".png"}]
    for doc, (links, _) in docs.items():
        for url, image, alt in links:
            try:
                u = urlsplit(url)
                if image and not alt.strip():
                    raise ValueError("image needs alt text")
                if u.scheme or u.netloc:
                    if image or u.scheme not in {"http", "https", "mailto"}:
                        raise ValueError("unsupported URL; images must be local")
                    continue
                if not url or u.path.startswith("/") or "\\" in u.path:
                    raise ValueError("expected a relative repository link")
                target = (doc.parent / unquote(u.path)).resolve() if u.path else doc
                if not target.is_relative_to(root) or not target.exists():
                    raise ValueError("missing/outside repository")
                if image and (not target.is_file() or target.suffix.lower() not in {".svg", ".png"}):
                    raise ValueError("expected local image file")
                if target.is_dir() and (target / "README.md").is_file():
                    target = target / "README.md"
                if u.fragment and target in docs and unquote(u.fragment) not in docs[target][1]:
                    raise ValueError("missing Markdown anchor")
            except (ValueError, OSError, RuntimeError) as exc:
                errors.append(f"{doc.relative_to(root)}: {url!r}: {exc}")
    for art in arts:
        try:
            (check_svg if art.suffix.lower() == ".svg" else check_png)(art)
        except (ValueError, OSError, ET.ParseError) as exc:
            errors.append(f"{art.relative_to(root)}: {exc}")
    return errors, len(docs), len(arts)


if __name__ == "__main__":
    problems, pages, images = check(ROOT)
    for problem in problems:
        print(problem)
    if not problems:
        print(f"OK: local links in {pages} Markdown files; {images} local SVG/PNG files")
    raise SystemExit(bool(problems))
