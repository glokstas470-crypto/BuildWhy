"""Read BuildKit SolveStatus (buildx --progress=rawjson) without retaining build logs."""
from __future__ import annotations

import json
import re
from typing import TextIO

# See moby/buildkit/client/graph.go and util/progress/progressui/display.go.
# Older display implementations pretty-printed each envelope over multiple lines.
_DIGEST = re.compile(r"(?:sha256:[0-9a-f]{64}|sha512:[0-9a-f]{128})\Z")
_MAX_RECORD = 4 * 1024 * 1024
_MAX_STREAM = 128 * 1024 * 1024
_MAX_VERTICES = 100_000
CATEGORIES = ("unknown", "completed_without_cached", "cached", "skipped", "failed")
METRICS = ("vertices", *CATEGORIES, "unrecognized_records")


def parse_progress(stream: TextIO) -> dict[str, int]:
    """Count unique solve vertices, not Dockerfile steps. Do not infer a cache miss.

    Non-JSON diagnostics are counted and never echoed. An entirely unrecognized
    stream is an error. Limits fail closed, rather than presenting a partial run
    as a complete summary. Both compact and indented SolveStatus are accepted.
    """
    states: dict[str, int] = {}
    recognized = skipped = total = 0
    parts: list[str] = []
    size = 0

    def consume(obj: object) -> None:
        nonlocal recognized, skipped
        if not isinstance(obj, dict):
            skipped += 1
            return
        event = {k.lower(): v for k, v in obj.items()}
        if not any(isinstance(event.get(k), list) for k in
                   ("vertexes", "statuses", "logs", "warnings")):
            skipped += 1
            return
        vertices = event.get("vertexes", [])
        if not isinstance(vertices, list):
            skipped += 1
            return
        recognized += 1
        for vertex in vertices:
            if not isinstance(vertex, dict):
                skipped += 1
                continue
            v = {k.lower(): value for k, value in vertex.items()}
            digest = v.get("digest")
            if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
                skipped += 1
                continue
            rank = 0
            if isinstance(v.get("error"), str) and v["error"]:
                rank = 4
            elif v.get("skipped") is True:
                rank = 3  # Skipped can have cached=true for old clients.
            elif v.get("cached") is True:
                rank = 2
            elif isinstance(v.get("completed"), str) and v["completed"]:
                rank = 1
            states[digest] = max(states.get(digest, 0), rank)
            if len(states) > _MAX_VERTICES:
                raise ValueError("progress exceeds the vertex limit")

    while True:
        line = stream.readline(_MAX_RECORD + 1)
        if not line:
            break
        total += len(line)
        if total > _MAX_STREAM:
            raise ValueError("progress exceeds the stream size limit")
        if len(line) > _MAX_RECORD:
            raise ValueError("progress exceeds the record size limit")
        clean = line.strip()
        if not clean:
            continue
        if parts:
            # BuildKit's legacy Go pretty printer emits the top-level closing
            # brace unindented; nested braces are indented. Avoid reparsing the
            # accumulating envelope once per line (quadratic on large logs).
            parts.append(line)
            size += len(line)
            if size > _MAX_RECORD:
                raise ValueError("progress exceeds the record size limit")
            if line.rstrip() != "}":
                continue
            raw = "".join(parts)
            parts.clear()
            size = 0
        elif clean == "{":
            parts = [line]
            size = len(line)
            continue
        else:
            raw = clean
        try:
            obj = json.loads(raw)
        except (ValueError, RecursionError):
            skipped += 1
        else:
            consume(obj)

    if parts:
        skipped += 1
    if not recognized:
        raise ValueError("no BuildKit SolveStatus records found; use --progress=rawjson")
    result = dict.fromkeys(CATEGORIES, 0)
    for rank in states.values():
        result[CATEGORIES[rank]] += 1
    return {"vertices": len(states), **result, "unrecognized_records": skipped}
