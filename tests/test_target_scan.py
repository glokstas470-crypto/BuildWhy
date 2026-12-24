"""Sparse captures must agree with selecting from a complete local context."""
from argparse import Namespace
from itertools import combinations_with_replacement
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from buildwhy import cli, context


class TargetScan(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "ctx"
        self.root.mkdir()
        self.put("Dockerfile", "FROM scratch AS docs\nCOPY archive /doc/\n"
                 "FROM scratch AS app\nCOPY src/*.py /app/\n"
                 "FROM scratch AS release\nCOPY --from=app /app/ /release/\n")
        for name in ("src/main.py", "archive/unrelated", "src/pkg.py/sub", "other/some.py",
                     "src/hidden", "src/ignored/nested/keep", "src/ignored/drop", "notes"):
            self.put(name, name)
        self.put(".dockerignore", "src/ignored\n!src/ignored/nested/keep\n")

    def put(self, name, content):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    def test_sparse_candidates_agree_with_eager_reference(self):
        source_sets = (".", "src", "src/*.py", "src/[im]*", "src/pkg.py/sub",
                       "missing/f", "src/ignored/nested", "*.py", "src/..", "archive",
                       "/src/main.py", "Dockerfile/absent", "other/some.py")
        full, _, digest = context.scan_context(self.root, Path("Dockerfile"))
        for sources in combinations_with_replacement(source_sets, 2):
            sparse, _, d = context.scan_context(self.root, Path("Dockerfile"), sources=sources)
            self.assertEqual(d, digest)
            for exclude in ((), ("**/*.py",), ("ignored/**", "!ignored/nested/keep")):
                self.assertEqual(context.select_sources(sparse, sources, exclude),
                                 context.select_sources(full, sources, exclude), (sources, exclude))

    def test_capture_reads_only_reachable_roots_and_matches_eager_snapshot(self):
        # Only record basenames of ordinary files actually opened for hashing.
        opened = []
        regular = context._regular
        def observe(parent, name, seen, **options):
            if options.get("digest") is not None:
                opened.append(name)
            return regular(parent, name, seen, **options)
        args = Namespace(context=self.root, output=self.root.parent / "sparse",
                         dockerfile="Dockerfile", target="release", platform=None,
                         build_arg=[], key_file=None, progress=None)
        with patch.object(context, "_regular", side_effect=observe):
            cli._capture(args)
        self.assertIn("main.py", opened)
        self.assertNotIn("unrelated", opened)
        self.assertNotIn("some.py", opened)
        self.assertNotIn("notes", opened)
        def eager(root, file, **kwargs):
            return context.scan_context(root, file)
        args.output = self.root.parent / "eager"
        with patch.object(cli, "scan_context", side_effect=eager):
            cli._capture(args)
        self.assertEqual(args.output.read_bytes(), (self.root.parent / "sparse").read_bytes())

    def test_no_sources_reads_controls_but_no_other_files(self):
        self.put(".dockerignore", "broken-**pattern")
        with self.assertRaisesRegex(ValueError, "complete path component"):
            context.scan_context(self.root, Path("Dockerfile"), sources=[])
        self.put(".dockerignore", "")
        with patch.object(context.os, "scandir", side_effect=AssertionError("walked empty plan")):
            # _require_posix checks membership of os.scandir in os.supports_fd;
            # the test double needs the same platform descriptor capability.
            with patch.object(context.os, "supports_fd", context.os.supports_fd | {context.os.scandir}):
                paths, _, _ = context.scan_context(self.root, Path("Dockerfile"), sources=[])
        self.assertEqual(paths, {})

    def test_fallback_and_prefix_dominance(self):
        self.assertEqual(context._scan_plan(["a/b/c", "a", "a/b/new"]), {"a": None})
        self.assertEqual(context._scan_plan(["a", "b/file.*"]), {"a": None, "b": None})
        self.assertIsNone(context._scan_plan(["a/b", "*.py"]))
        self.assertIsNone(context._scan_plan(f"d{i}/f" for i in range(16500)))
