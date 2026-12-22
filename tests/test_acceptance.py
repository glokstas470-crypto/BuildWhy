"""Independent end-to-end tests: exercise the same module CLI used by developers.

All files, paths and progress records below are synthetic. The rawjson shapes are
based on moby/buildkit/client/graph.go and progressui's rawJSONDisplay encoder.
A fixture is NOT a substitute for running a live builder.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
SENTINEL = "BQ_private_fixture_857dc6c"
CONTENT = b"BQ_fixture_file_420dd1a"
STAMP = "2026-01-01T12:30:45Z"


@unittest.skipUnless(os.name == "posix", "local path capture requires a POSIX filesystem")
class PublicCLI(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.ctx = self.base / "context"
        self.ctx.mkdir()
        self.put("Dockerfile", "FROM scratch\nCOPY . /data\n")

    def put(self, name, value):
        path = self.ctx / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode() if isinstance(value, str) else value)
        return path

    def cli(self, *args, ok=True):
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "buildwhy", *map(str, args)],
            cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=8, env=dict(os.environ, PYTHONHASHSEED="random"),
        )
        if ok:
            self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        else:
            self.assertNotEqual(proc.returncode, 0, proc.stdout.decode(errors="replace"))
            self.assertNotIn(b"Traceback (most recent call last)", proc.stderr)
        return proc

    def capture(self, name, *opts, ok=True):
        path = self.base / name
        proc = self.cli("snapshot", "--context", self.ctx, "--output", path, *opts, ok=ok)
        return path, proc

    def compare(self, a, b):
        data = self.cli("compare", a, b, "--format", "json").stdout
        self.assertIsInstance(json.loads(data), dict)
        return data, self.cli("compare", a, b).stdout

    def test_target_includes_only_reachable_causes_and_shows_affected_stage(self):
        self.put("Dockerfile", """FROM scratch AS unrelated
COPY exp.txt /exp
FROM scratch AS compiler
COPY src/ /src/
FROM scratch AS release
COPY --from=compiler /src/ /app/
""")
        src = self.put("src/app.txt", "revision one")
        unused = self.put("exp.txt", "independent")
        a, _ = self.capture("a.json", "--target", "release")
        src.write_text("revision two")
        unused.write_text("independent later edit")
        b, _ = self.capture("b.json", "--target", "release")
        for snapshot in (a, b):
            self.assertNotIn(b"exp.txt", snapshot.read_bytes())
        machine, human = self.compare(a, b)
        for out in (machine, human):
            self.assertIn(b"src/app.txt", out)
            self.assertIn(b"compiler", out)
            self.assertIn(b"release", out)
            self.assertNotIn(b"exp.txt", out)
        report = json.loads(machine)
        self.assertEqual(report["status"], "changes_detected")
        changes = [f for f in report["findings"] if f["kind"] == "local_inputs_changed"]
        self.assertEqual([(f["stage"], f["files"]["changed"]) for f in changes],
                         [("compiler", ["src/app.txt"])])
        self.assertEqual(set(report["affected_stages"]), {"compiler", "release"})
        self.assertNotIn(str(self.ctx).encode(), machine)

    def test_switching_dependency_does_not_invent_file_additions_for_newly_active_stage(self):
        dockerfile = """FROM scratch AS original
COPY original-asset.txt /artifact
FROM scratch AS replacement
COPY replacement-asset.txt /artifact
FROM scratch AS release
COPY --from=STAGE /artifact /app
"""
        # Both assets already existed before the base dependency was changed.
        # Only paths reachable from that revision's selected target may be saved.
        self.put("original-asset.txt", "one")
        self.put("replacement-asset.txt", "two")
        self.put("Dockerfile", dockerfile.replace("STAGE", "original"))
        a, _ = self.capture("old", "--target", "release")
        self.put("Dockerfile", dockerfile.replace("STAGE", "replacement"))
        b, _ = self.capture("new", "--target", "release")
        self.assertIn(b"original-asset.txt", a.read_bytes())
        self.assertNotIn(b"replacement-asset.txt", a.read_bytes())
        self.assertNotIn(b"original-asset.txt", b.read_bytes())
        self.assertIn(b"replacement-asset.txt", b.read_bytes())
        report = json.loads(self.compare(a, b)[0])
        self.assertEqual(report["status"], "changes_detected")
        findings = report["findings"]
        self.assertTrue(any(f["stage"] == "release" for f in findings))
        self.assertTrue(any(f["stage"] == "replacement" and "reach" in f["kind"]
                            for f in findings))
        self.assertFalse(any(f["stage"] == "replacement" and "files" in f for f in findings))
        self.assertFalse(any(f["stage"] == "original" for f in findings))

    def test_relevance_masks_dockerignore_specificity_and_secret_files(self):
        self.put("docker/ci.Dockerfile", "FROM scratch\nCOPY . /app\n")
        self.put(".dockerignore", "*.public\n")
        self.put("docker/ci.Dockerfile.dockerignore", "*.private\n!allowed.private\n")
        good = self.put("app.public", "new")
        allowed = self.put("allowed.private", "permitted")
        forbidden = self.put("drop.private", SENTINEL)
        git = self.put(".git/private-log", "sensitive")
        opts = ["--dockerfile", "docker/ci.Dockerfile"]
        a, _ = self.capture("a", *opts)
        for p in (good, allowed, forbidden, git):
            p.write_text("changed")
        b, _ = self.capture("b", *opts)
        for out in self.compare(a, b):
            self.assertIn(b"app.public", out)
            self.assertIn(b"allowed.private", out)
            self.assertNotIn(b"drop.private", out)
            self.assertNotIn(b"private-log", out)
        self.assertNotIn(SENTINEL.encode(), a.read_bytes())

    def test_deterministic_across_reads_touch_and_external_symlink_target_change(self):
        ext = self.base / "outside"
        ext.write_text("one")
        (self.ctx / "pointer").symlink_to(ext)
        tracked = self.put("readme", CONTENT)
        os.mkfifo(self.ctx / "queue", 0o600)
        a, _ = self.capture("a")
        os.utime(tracked, (1, 1))
        ext.write_text("two")
        b, _ = self.capture("b")
        self.assertEqual(a.read_bytes(), b.read_bytes())
        self.assertNotIn(CONTENT, a.read_bytes())
        self.assertNotIn(str(ext).encode(), a.read_bytes())

    def test_meaningful_modes_and_presence_are_detected(self):
        p = self.put("script", "#!/bin/sh\n:")
        p.chmod(0o644)
        old = self.put("obsolete", "will disappear")
        a, _ = self.capture("a")
        p.chmod(0o755)
        old.unlink()
        self.put("created", "new")
        b, _ = self.capture("b")
        for output in self.compare(a, b):
            for path in (b"script", b"obsolete", b"created"):
                self.assertIn(path, output)

    def test_snapshot_can_never_destroy_selected_dockerfile(self):
        original = (self.ctx / "Dockerfile").read_bytes()
        self.cli("snapshot", "--context", self.ctx, "--output", self.ctx / "Dockerfile", ok=False)
        self.assertEqual(original, (self.ctx / "Dockerfile").read_bytes())

    def test_symlinked_dockerfile_refused_and_target_not_disclosed(self):
        outside = self.base / "outside"
        outside.write_text("FROM scratch\nRUN echo " + SENTINEL + "\n")
        (self.ctx / "Dockerfile").unlink()
        (self.ctx / "Dockerfile").symlink_to(outside)
        out, proc = self.capture("no", ok=False)
        self.assertFalse(out.exists())
        self.assertNotIn(SENTINEL.encode(), proc.stdout + proc.stderr)

    def test_capture_never_emits_an_artifact_its_own_version_refuses_to_read(self):
        # This exceeds the v1 stage limit but is small enough for a false
        # success response to be easy to overlook during manual testing.
        self.put("Dockerfile", "".join("FROM scratch AS stage%d\n" % i for i in range(513)))
        path, _ = self.capture("oversized", ok=False)
        self.assertFalse(path.exists())

    def test_symlink_loop_produces_a_clean_cli_error(self):
        loop = self.base / "cycle"
        loop.symlink_to(loop)
        self.cli("snapshot", "--context", self.ctx, "--output", loop, ok=False)
        self.assertTrue(loop.is_symlink())

    def test_attach_progress_never_rescans_a_later_checkout(self):
        self.put("app", "before")
        a, _ = self.capture("pre-build")
        self.put("app", "after build")
        log = self.base / "progress"
        log.write_text(json.dumps({"vertexes": [{"digest": "sha256:" + "9"*64,
                        "cached": True, "completed": STAMP, "name": SENTINEL}]}) + "\n")
        b = self.base / "enriched"
        self.cli("attach-progress", a, "--progress", log, "--output", b)
        left, right = json.loads(a.read_bytes()), json.loads(b.read_bytes())
        self.assertEqual(right.pop("progress")["cached"], 1)
        self.assertIsNone(left.pop("progress"))
        self.assertEqual(left, right)
        self.assertNotIn(SENTINEL.encode(), b.read_bytes())
        self.assertEqual(json.loads(self.compare(a, b)[0])["status"], "no_observed_change")

    def test_invalid_baseline_has_clean_error_and_does_not_clobber_output(self):
        b, _ = self.capture("good")
        a = self.base / "bad"
        out = self.base / "out"
        for value in (b"{", b"null", b"[]", b"{}", b'{"schema_version":200}'):
            with self.subTest(value=value):
                a.write_bytes(value)
                out.write_bytes(b"keep until success")
                self.cli("compare", a, b, "--output", out, ok=False)
                self.assertEqual(out.read_bytes(), b"keep until success")

    def test_compare_output_must_not_overwrite_input(self):
        a, _ = self.capture("a")
        b, _ = self.capture("b")
        before = a.read_bytes()
        self.cli("compare", a, b, "--output", a, ok=False)
        self.assertEqual(a.read_bytes(), before)

    def test_no_plaintext_values_words_or_stream_payloads_in_artifacts(self):
        self.put("Dockerfile", f"FROM scratch\nARG SWITCH\nCOPY fixture /src\nRUN echo {SENTINEL}\n")
        self.put("fixture", CONTENT)
        d = lambda n: "sha256:" + str(n)*64
        encoded = base64.b64encode(SENTINEL.encode()).decode()
        log = self.base / "raw.ndjson"
        records = [
            {"vertexes": [{"digest": d(1), "name": "RUN " + SENTINEL, "started": STAMP}]},
            {"logs": [{"vertex": d(1), "stream": 1, "timestamp": STAMP, "data": encoded}]},
            {"vertexes": [{"digest": d(1), "name": SENTINEL, "completed": STAMP, "cached": True},
                          {"digest": d(2), "name": SENTINEL, "completed": STAMP},
                          {"digest": d(3), "name": SENTINEL, "completed": STAMP, "cached": True, "skipped": True},
                          {"digest": d(4), "error": SENTINEL, "completed": STAMP}]},
        ]
        log.write_text("".join(json.dumps(record) + "\n" for record in records))
        p, proc = self.capture("a", "--progress", log, "--build-arg", "SWITCH=" + SENTINEL)
        b, _ = self.capture("b", "--progress", log, "--build-arg", "SWITCH=changed")
        report, human = self.compare(p, b)
        for out in (p.read_bytes(), b.read_bytes(), proc.stdout + proc.stderr, report, human):
            for forbidden in (SENTINEL.encode(), encoded.encode(), CONTENT, str(self.base).encode()):
                self.assertNotIn(forbidden, out)
        progress = json.loads(p.read_bytes())["progress"]
        self.assertIsInstance(progress, dict)
        self.assertEqual(progress["vertices"], 4)
        self.assertEqual(progress["cached"], 1)
        self.assertEqual(progress["skipped"], 1)
        self.assertEqual(progress["completed_without_cached"], 1)
        self.assertEqual(progress["failed"], 1)

    def test_output_and_progress_cannot_contaminate_build_context(self):
        for name in ("new-snapshot.json", ".dockerignore"):
            self.cli("snapshot", "--context", self.ctx, "--output", self.ctx / name, ok=False)
            self.assertFalse((self.ctx / name).exists())
        nested = self.ctx / "progress.json"
        nested.write_text("{}")
        path, _ = self.capture("external-output", "--progress", nested, ok=False)
        self.assertFalse(path.exists())

    def test_shared_private_key_compatible_and_distinct_or_unkeyed_not_comparable(self):
        self.put("a", "first")
        key = self.base / "k1"
        key2 = self.base / "k2"
        key.write_bytes(b"private1" * 8)
        key2.write_bytes(b"private2" * 8)
        for k in (key, key2):
            k.chmod(0o600)
        a, _ = self.capture("a", "--key-file", key)
        self.put("a", "second")
        b, _ = self.capture("b", "--key-file", key)
        different, _ = self.capture("k2-output", "--key-file", key2)
        plain, _ = self.capture("plain")
        self.assertEqual(json.loads(self.compare(a, b)[0])["status"], "changes_detected")
        for incompatible in (different, plain):
            self.cli("compare", a, incompatible, ok=False)
        self.assertNotIn(key.read_bytes(), a.read_bytes())
        self.assertNotIn(str(key).encode(), a.read_bytes())

    def test_unused_paths_and_cache_store_conditions_are_not_claimed(self):
        self.put("Dockerfile", "FROM scratch AS building\nCOPY app.txt /app\n")
        self.put("app.txt", "same")
        a, _ = self.capture("a")
        self.put("README", "not selected")
        b, _ = self.capture("b")
        contents, _ = self.compare(a, b)
        report = json.loads(contents)
        self.assertEqual(report["status"], "no_observed_change")
        self.assertFalse(report["findings"])
        self.assertFalse(report["affected_stages"])
        self.assertNotIn(b"README", contents)


if __name__ == "__main__":
    unittest.main()
