"""Synthetic gate-mechanics tests; these tests do NOT execute Docker/BuildKit."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_live_buildx.py"
_SPEC = importlib.util.spec_from_file_location("buildwhy_fixture_gate", _SCRIPT)
gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gate)
A, B = "sha256:" + "a" * 64, "sha256:" + "b" * 64
WHEN = "2025-01-01T00:00:01.000Z"
WEBSITE = "[website 1/1] COPY web/ /site/"
RELEASE = "[release 1/1] COPY --from=website /site/ /srv/"
HIT = "cached=true + completed"
NOT_REPORTED = "completed without cached=true"


def record(digest=A, **kw):
    return {"digest": digest, **kw}


def log(*vertices, pretty=False):
    return json.dumps({"vertexes": list(vertices)}, indent=2 if pretty else None) + "\n"


class SyntheticGateTests(unittest.TestCase):
    def test_joins_out_of_order_partial_updates_by_digest(self):
        raw = log(record(B, name="[internal] load context", cached=True, completed=WHEN))
        raw += log(record(cached=True), pretty=True)
        raw += log(record(completed=WHEN)) + log(record(name=WEBSITE))
        self.assertEqual(gate.target_state(raw, "website"), HIT)
        self.assertEqual(gate.target_state(log(record(name=RELEASE, completed=WHEN)), "release"), NOT_REPORTED)

    def test_positive_controls_never_accept_an_internal_hit(self):
        raw = log(record(name="[internal] load build definition", cached=True, completed=WHEN),
                  record(B, name=WEBSITE, completed=WHEN))
        observed = gate.target_state(raw, "website")
        for case in ("warm", "mtime-only", "ignored-only", "unreachable-only"):
            with self.subTest(case=case), self.assertRaises(gate.Inconclusive):
                gate.check_state(case, "website", observed)
        self.assertEqual(observed, NOT_REPORTED)
        with self.assertRaises(gate.Mismatch):
            gate.check_state("included-edit", "website", HIT)

    def test_blocked_or_incomplete_target_never_counts_as_cached(self):
        for more in ({}, {"skipped": True, "completed": WHEN}, {"error": "fake", "completed": WHEN},
                     {"skipped": "true", "completed": WHEN}, {"completed": "not a timestamp"}):
            with self.subTest(more=more), self.assertRaises(gate.Inconclusive):
                gate.target_state(log(record(name=WEBSITE, cached=True, **more)), "website")

    def test_rejects_unknown_partial_or_ambiguous_labels(self):
        for raw in (log(record(name="[internal] COPY web/ /site/", completed=WHEN)),
                    log(record(name="[release 1/1] COPY web/ /site/", completed=WHEN)),
                    log(record(name=WEBSITE + " extra", completed=WHEN)),
                    log(record(name=WEBSITE, completed=WHEN), record(B, name=WEBSITE, completed=WHEN)),
                    log(record(name=WEBSITE, completed=WHEN)) + log(record(name="different operation"))):
            with self.subTest(raw=raw), self.assertRaises(gate.Inconclusive):
                gate.target_state(raw, "website")

    def test_optional_prefix_on_known_fixture_operand(self):
        for prefix in ("", "[ 1/1] ", "[linux/amd64 1/1] ", "[linux/amd64 website  1/1] "):
            raw = log(record(name=prefix + gate.LABELS["website"], completed=WHEN, cached=True))
            self.assertEqual(gate.target_state(raw, "website"), HIT)

    def test_legacy_capitalized_and_pretty_envelopes(self):
        raw = json.dumps({"Vertexes": [{"Digest": A, "Name": WEBSITE},
                                       {"Digest": A, "Cached": True, "Completed": WHEN}]}, indent=2)
        self.assertEqual(gate.target_state("ordinary diagnostic\n" + raw, "website"), HIT)
        with self.assertRaises(gate.Inconclusive):
            gate.target_state("{not json}", "website")

    def test_real_cli_six_way_plan_with_synthetic_build_adapter(self):
        # Real public snapshot/attach-progress/compare subprocesses. ONLY this
        # injected adapter supplies manufactured vertices/exports; it cannot
        # establish anything about an installed Docker engine or its cache.
        original = subprocess.run
        calls = []
        def fake_or_real(cmd, **kw):
            if cmd[0] != "synthetic-buildx":
                return original(cmd, **kw)
            self.assertEqual(cmd[1:3], ["buildx", "build"])
            self.assertEqual(cmd[cmd.index("--builder") + 1], "default")
            self.assertEqual(cmd[cmd.index("--platform") + 1], "linux/amd64")
            self.assertEqual(cmd[cmd.index("--network") + 1], "none")
            self.assertIn("--progress=rawjson", cmd)
            self.assertNotIn("--push", cmd)
            target = cmd[cmd.index("--target") + 1]
            case = gate.CASES[len(calls) // 2]
            calls.append((case, target))
            dest = Path(cmd[cmd.index("--output") + 1].removeprefix("type=local,dest="))
            exported = dest / ("site" if target == "website" else "srv") / "index.html"
            exported.parent.mkdir(parents=True)
            content = (Path(cmd[-1]) / "web/index.html").read_bytes()
            exported.write_bytes(content)
            positive = case in ("warm", "mtime-only", "ignored-only", "unreachable-only")
            stream = log(record(name=WEBSITE if target == "website" else RELEASE, completed=WHEN,
                                cached=positive))
            kw["stderr"].write(stream.encode())
            return subprocess.CompletedProcess(cmd, 0)
        with tempfile.TemporaryDirectory() as home, patch.object(
                gate, "local_docker", return_value=(["synthetic-buildx"], {"HOME": home})), patch.object(
                subprocess, "run", side_effect=fake_or_real), redirect_stdout(io.StringIO()) as result:
            import os
            original_umask = os.umask(0o077)
            try:
                gate.live()
            finally:
                os.umask(original_umask)
        self.assertEqual(calls, [(c, t) for c in gate.CASES for t in ("website", "release")])
        self.assertIn("five CLI comparisons", result.getvalue())


if __name__ == "__main__":
    unittest.main()
