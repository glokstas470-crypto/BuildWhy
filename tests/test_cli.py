"""Process-level file safety and small input/output invariants."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from buildwhy.cli import _json

ROOT = Path(__file__).resolve().parents[1]


class EntryIntegrity(unittest.TestCase):
    def test_serialized_size_guard_matches_encoded_size(self):
        values = [{}, [], {"file": "Ω"}, {"many": list(range(13))}]
        for value in values:
            with self.subTest(value=value):
                data = _json(value)
                self.assertEqual(_json(value, limit=len(data)), data)
                with self.assertRaises(ValueError):
                    _json(value, limit=len(data) - 1)

    def run_cli(self, *items, env=None):
        return subprocess.run([sys.executable, "-B", "-m", "buildwhy", *map(str, items)],
                              cwd=ROOT, env=env, capture_output=True, timeout=15)

    def test_explicit_env_only_matches_literal_and_never_echoes_value(self):
        with tempfile.TemporaryDirectory() as area:
            t = Path(area).resolve()
            (t / "app").mkdir()
            (t / "app/Dockerfile").write_text("FROM scratch\nARG MODE\n")
            def snap(dest, *options, env=None):
                return self.run_cli("snapshot", "--context", t / "app",
                                    "--output", t / dest, *options, env=env)
            env = dict(os.environ, MODE="public-but-not-logged", UNRELATED="no-read")
            a = snap("a", "--build-arg", "MODE", env=env)
            b = snap("b", "--build-arg", "MODE=public-but-not-logged")
            self.assertEqual(a.returncode, 0, a.stderr)
            self.assertEqual(b.returncode, 0, b.stderr)
            self.assertEqual((t / "a").read_bytes(), (t / "b").read_bytes())
            payload = (t / "a").read_bytes() + a.stdout + a.stderr
            self.assertNotIn(b"public-but-not-logged", payload)
            self.assertNotIn(b"UNRELATED", payload)
            bad = snap("bad", "--build-arg", "UNSET", env={})
            self.assertEqual(bad.returncode, 2)
            self.assertFalse((t / "bad").exists())

    def test_concurrent_cli_writers_publish_only_complete_private_artifacts(self):
        with tempfile.TemporaryDirectory() as area:
            root = Path(area).resolve()
            context = root / "src"
            context.mkdir()
            (context / "Dockerfile").write_text("FROM scratch\nARG VAR\nCOPY page /app/\n")
            (context / "page").write_text("resource")
            out = root / "output.json"

            def writer(i):
                return self.run_cli("snapshot", "--context", context, "--output", out,
                                    "--build-arg", f"VAR={i}")
            first = writer(0)
            self.assertEqual(first.returncode, 0, first.stderr)
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                tasks = [pool.submit(writer, i) for i in range(16)]
                reads = 0
                while not all(f.done() for f in tasks):
                    self.assertEqual(json.loads(out.read_bytes())["schema_version"], 1)
                    reads += 1
                for result in [f.result() for f in tasks]:
                    self.assertEqual(result.returncode, 0, result.stderr)
            self.assertGreater(reads, 0)
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
            self.assertEqual(list(root.glob(".buildwhy-*")), [])
            compare = self.run_cli("compare", out, out, "--format", "json")
            self.assertEqual(compare.returncode, 0, compare.stderr)
            self.assertEqual(json.loads(compare.stdout)["status"], "no_observed_change")


if __name__ == "__main__":
    unittest.main()
