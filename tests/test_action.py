"""Run the composite action's actual shell line, without GitHub credentials."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "action.yml"


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.workdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.workdir.cleanup)
        root = Path(self.workdir.name)
        self.workspace = root / "calling repository"
        self.ctx = self.workspace / "demo context"
        self.temp = root / "runner temp"
        self.outputs = root / "step outputs"
        shutil.copytree(ROOT / "examples/demo/context", self.ctx)
        self.temp.mkdir()
        # A context/calling workspace can contain unrelated modules with the
        # same names. Neither should be in the trusted tool's import path.
        (self.workspace / "buildwhy.py").write_text("print('wrong workspace module')\n")
        self.env = {
            "PATH": os.environ["PATH"],
            "GITHUB_WORKSPACE": str(self.workspace),
            "GITHUB_OUTPUT": str(self.outputs),
            "RUNNER_TEMP": str(self.temp),
            "BW_ACTION_PATH": str(ROOT),
            "PYTHONPATH": str(self.workspace),
        }

    def invoke(self, **env):
        shell = next(
            line.strip()[5:] for line in ACTION.read_text(encoding="utf-8").splitlines()
            if line.strip().startswith("run: ")
        )
        self.assertNotIn("${{", shell)
        self.outputs.write_text("", encoding="utf-8")
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", shell],
            cwd=self.workspace, env={**self.env, **env}, capture_output=True, text=True,
        )

    def successful(self, **env) -> Path:
        result = self.invoke(**env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        lines = self.outputs.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        name, sep, value = lines[0].partition("=")
        self.assertEqual((name, sep), ("path", "="))
        path = Path(value)
        self.assertTrue(path.is_relative_to(self.temp))
        self.assertEqual(path.parent.stat().st_mode & 0o077, 0)
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        return path

    def rejected(self, reason, **env):
        result = self.invoke(**env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)
        self.assertEqual(self.outputs.read_text(encoding="utf-8"), "")
        return result

    def test_two_snapshots_and_reports(self):
        def snapshot():
            return self.successful(BW_CONTEXT=self.ctx.name, BW_TARGET="release",
                                   BW_BUILD_ARGS="DISPLAY=a value with spaces\nLOCALE=en_US\n")
        old = snapshot()
        (self.ctx / "web/index.html").write_text("changed")
        (self.ctx / "local/dev.txt").write_text("ignored")
        new = snapshot()
        self.assertNotEqual(old, new)
        self.assertNotIn("a value with spaces", new.read_text())
        for fmt in ["text", "json"]:
            with self.subTest(fmt=fmt):
                path = self.successful(BW_MODE="compare", BW_FORMAT=fmt, BW_OLD=str(old), BW_NEW=str(new))
                report = path.read_text(encoding="utf-8")
                self.assertIn("web/index.html", report)
                self.assertNotIn("local/dev.txt", report)
                if fmt == "json":
                    self.assertIsInstance(json.loads(report), dict)

    def test_wrong_mode_and_missing_or_external_paths(self):
        self.rejected("mode must be", BW_MODE="other")
        self.rejected("does not exist", BW_CONTEXT="absence")
        self.rejected("must be in the workspace", BW_CONTEXT="/")
        self.rejected("outside the build context", BW_CONTEXT=str(self.temp))
        self.rejected("outside the build context", BW_CONTEXT=self.ctx.name,
                      BW_PROGRESS=str(self.ctx / "web/index.html"))
        self.rejected("outside the build context", BW_CONTEXT=self.ctx.name,
                      BW_KEY_FILE=str(self.ctx / "web/index.html"))
        self.rejected("relative to and inside", BW_CONTEXT=self.ctx.name, BW_DOCKERFILE="../Dockerfile")
        self.rejected("nonempty single-line", BW_MODE="compare")
        self.rejected("format must be", BW_MODE="compare", BW_FORMAT="html")

    def test_explicit_public_args_only(self):
        result = self.rejected("NAME=value", BW_CONTEXT=self.ctx.name,
                               BW_BUILD_ARGS="DO_NOT_ECHO_ME", DO_NOT_ECHO_ME="not a parameter")
        self.assertNotIn("DO_NOT_ECHO_ME", result.stderr)
        self.assertNotIn("not a parameter", result.stderr)

    def test_key_file_and_cli_failure(self):
        key = self.temp / "secret-key"
        key.write_bytes(bytes(range(64)))
        key.chmod(0o600)
        out = self.successful(BW_CONTEXT=self.ctx.name, BW_KEY_FILE=str(key))
        self.assertNotIn(str(key), out.read_text())
        self.rejected("CLI snapshot failed", BW_CONTEXT=self.ctx.name, BW_DOCKERFILE="missing")

    def test_newline_paths_are_rejected_without_echo(self):
        result = self.rejected("single-line", BW_CONTEXT="x\nprivate value")
        self.assertNotIn("private value", result.stderr)

    def test_attach_progress_to_prebuild_snapshot_without_context(self):
        before = self.successful(BW_CONTEXT=self.ctx.name)
        before_bytes = before.read_bytes()
        progress = self.temp / "raw.jsonl"
        # Synthetic SolveStatus; no Docker daemon required for the adapter test.
        progress.write_text(json.dumps({"Vertexes": [
            {"Digest": "sha256:" + "a" * 64, "Cached": True, "Name": "synthetic private command"}
        ]}) + "\n", encoding="utf-8")
        shutil.rmtree(self.ctx)
        after = self.successful(BW_MODE="attach-progress", BW_PROGRESS=str(progress), BW_SNAPSHOT=str(before))
        captured = after.read_text()
        self.assertNotIn("synthetic private command", captured)
        self.assertEqual(json.loads(captured)["progress"]["cached"], 1)
        self.assertEqual(before.read_bytes(), before_bytes)

    def test_demo_real_cli(self):
        out = self.temp / "saved report"
        command = [os.sys.executable, "-I", "-B", str(ROOT / "examples/demo/run.py"),
                   "--output-dir", str(out)]
        first = subprocess.run(command, cwd=self.workspace, env=self.env, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("web/index.html", first.stdout)
        self.assertNotIn("local/dev.txt", (out / "report.txt").read_text())
        self.assertIsInstance(json.loads((out / "report.json").read_text()), dict)
        second = subprocess.run(command, cwd=self.workspace, env=self.env, capture_output=True, text=True)
        self.assertNotEqual(second.returncode, 0, "must not clobber a previous demo")

if __name__ == "__main__":
    unittest.main()
