from concurrent.futures import ThreadPoolExecutor
from itertools import product
import fnmatch
import hashlib
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from buildwhy.context import read_context_file, scan_context, select_sources


@unittest.skipUnless(os.name == "posix", "scanner requires POSIX")
class ContextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "context"
        self.root.mkdir()

    def write(self, path, content=b"data"):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        return dest

    def scan(self, **kw):
        return scan_context(self.root, Path("Dockerfile"), **kw)

    def test_fingerprints_metadata_and_privacy(self):
        f = self.write("a", b"never disclose bytes")
        f.chmod(0o644)
        (self.root / "d").mkdir()
        (self.root / "sym").symlink_to("../secret-identifier")
        m, warnings, digest = self.scan()
        self.assertEqual(list(m), ["a", "d", "sym"])
        self.assertEqual(digest, "")
        self.assertTrue(all(re.fullmatch("[0-9a-f]{64}", v) for v in m.values()))
        self.assertEqual(len(set(m.values())), 3)
        self.assertNotIn("never disclose", repr((m, warnings)))
        self.assertNotIn("secret-identifier", repr((m, warnings)))
        self.assertNotIn(self.tmp.name, repr((m, warnings)))
        self.assertTrue(any("links" in w for w in warnings))
        os.utime(f, ns=(1_000_000, 123_456_789))
        self.assertEqual(self.scan()[0], m, "mtime alone is not an input")
        f.chmod(0o755)
        self.assertNotEqual(self.scan()[0]["a"], m["a"])
        f.chmod(0o644)
        f.write_bytes(b"other")
        self.assertNotEqual(self.scan()[0]["a"], m["a"])

    def test_default_git_ignore_explicit_exclusions(self):
        for path in ["a/.git/HEAD", ".git/config", "out/snap.json", "keep", "named/.git"]:
            self.write(path)
        self.write(".dockerignore", b"!.git/config\n")
        m, _, _ = self.scan(exclude_paths=["out", self.root / "keep", self.root.parent / "unrelated"])
        self.assertEqual(set(m), {"a", "named", ".dockerignore"})
        with self.assertRaises(ValueError):
            self.scan(exclude_paths=[self.root])

    def test_last_match_root_anchoring_and_reinclusion(self):
        self.write(".dockerignore", b"/foo/\n!foo/ok\nfoo/ok/a.log\n*.md\n")
        for path in ["foo/ok/a.log", "foo/ok/a", "foo/b", "nested/foo/b", "top.md", "nested/top.md"]:
            self.write(path)
        m, _, digest = self.scan()
        self.assertEqual(set(m), {"foo", "foo/ok", "foo/ok/a", "nested", "nested/foo",
                                  "nested/foo/b", "nested/top.md", ".dockerignore"})
        self.assertEqual(digest, hashlib.sha256((self.root / ".dockerignore").read_bytes()).hexdigest())

    def test_inactive_parent_exception_does_not_unignore_secret_child(self):
        self.write(".dockerignore", b"dir/private\n!dir\n")
        self.write("dir/private")
        self.write("dir/public")
        self.assertEqual(set(self.scan()[0]), {".dockerignore", "dir", "dir/public"})

    def test_double_star_bom_comments_and_classes(self):
        self.write(".dockerignore", b"\xef\xbb\xbf# comment\r\n**/cache/\r\n**/*.tmp\n[xy]?.o\n.\n")
        for path in ["x1.o", "y2.o", "zz.o", "cache/k", "a/b/cache/k", "a/x1.o", "k.tmp",
                     "nested/k.tmp", "nested/k.tmp.txt", ".k.tmp.txt"]:
            self.write(path)
        m, _, _ = self.scan()
        self.assertTrue({"zz.o", "a/x1.o", "nested/k.tmp.txt", ".k.tmp.txt"} <= m.keys())
        self.assertFalse({"x1.o", "y2.o", "cache", "a/b/cache/k", "k.tmp", "nested/k.tmp"} & m.keys())

    def test_sibling_ignore_precedence_even_empty(self):
        self.write("docker/dev.Dockerfile")
        self.write(".dockerignore", b"foo\n")
        self.write("foo")
        self.write("bar")
        specific = self.write("docker/dev.Dockerfile.dockerignore", b"bar\n")
        dockerfile = self.root / "docker/dev.Dockerfile"
        m, _, digest = scan_context(self.root, dockerfile)
        self.assertIn("foo", m)
        self.assertNotIn("bar", m)
        self.assertEqual(digest, hashlib.sha256(b"bar\n").hexdigest())
        specific.write_bytes(b"")
        m, _, digest = scan_context(self.root, dockerfile)
        self.assertTrue({"foo", "bar"} <= m.keys())
        self.assertEqual(digest, hashlib.sha256(b"").hexdigest())

    def test_outside_directory_link_does_not_read_through(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "must-not-read").write_text("do not copy")
        (self.root / "d").symlink_to(outside, target_is_directory=True)
        before = self.scan()
        self.assertEqual(list(before[0]), ["d"])
        (outside / "must-not-read").write_text("changed")
        self.assertEqual(self.scan(), before)
        with self.assertRaises(ValueError):
            read_context_file(self.root, Path("d/must-not-read"))
        with self.assertRaises(ValueError):
            read_context_file(self.root, outside / "must-not-read")

    def test_symlinked_ignore_file_fails_closed(self):
        outside = self.root.parent / "external-private"
        outside.write_text("# private value")
        (self.root / ".dockerignore").symlink_to(outside)
        with self.assertRaises(ValueError) as cm:
            self.scan()
        self.assertNotIn("private", str(cm.exception))

    def test_invalid_ignore_fails_closed_without_echoing_rules(self):
        for raw in (b"private-[\n", b"!\n", b"private-**abc\n", b"\xff\xfe"):
            with self.subTest(raw=raw):
                self.write(".dockerignore", raw)
                with self.assertRaises(ValueError) as cm:
                    self.scan()
                self.assertNotIn("private-", str(cm.exception))

    def test_special_file_not_opened(self):
        os.mkfifo(self.root / "input")
        self.write("ok")
        m, warnings, _ = self.scan()
        self.assertEqual(list(m), ["ok"])
        self.assertTrue(any("Special files" in w for w in warnings))

    def test_streaming_and_size_bound(self):
        data = b"a" * (1024 * 1024 + 17)
        self.write("Dockerfile", data)
        self.assertEqual(read_context_file(self.root, Path("Dockerfile")), data)
        with self.assertRaises(ValueError):
            read_context_file(self.root, Path("Dockerfile"), max_bytes=len(data) - 1)

    def test_file_replaced_by_symlink_during_open(self):
        victim = self.write("victim")
        secret = self.root.parent / "secret"
        secret.write_text("not to be read")
        original = os.open
        starts = []
        def switch(path, flags, *args, **kwargs):
            if path == "victim":
                starts.append(True)
                victim.unlink()
                victim.symlink_to(secret)
            return original(path, flags, *args, **kwargs)
        with patch("buildwhy.context.os.open", switch):
            with self.assertRaises(ValueError):
                self.scan()
        self.assertTrue(starts)
        self.assertEqual(secret.read_text(), "not to be read")

    def test_visited_entries_limit_is_checked_before_ignores(self):
        self.write(".dockerignore", b"ignored*\n")
        self.write("ignored-a")
        self.write("ignored-b")
        with patch("buildwhy.context._MAX_ENTRIES", 2):
            with self.assertRaisesRegex(ValueError, "visited entry limit"):
                self.scan()

    def test_parallel_captures_do_not_share_ignore_state(self):
        self.write("a.Dockerfile")
        self.write("b.Dockerfile")
        self.write("a.Dockerfile.dockerignore", b"only-b\n")
        self.write("b.Dockerfile.dockerignore", b"only-a\n")
        self.write("only-a")
        self.write("only-b")
        def capture(letter):
            files, _, _ = scan_context(self.root, Path(letter + ".Dockerfile"))
            return set(files) & {"only-a", "only-b"}
        cases = ["a", "b"] * 24
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(capture, cases)), [{"only-" + c} for c in cases])

    def test_concurrent_file_change_detected(self):
        f = self.write("mutating", b"123456")
        original = os.read
        once = []
        def change(fd, n):
            data = original(fd, n)
            if data and not once:
                once.append(True)
                f.write_bytes(b"abcdefghijkl")
            return data
        with patch("buildwhy.context.os.read", change):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.scan()

    def test_excluded_tree_is_not_hashed(self):
        self.write(".dockerignore", b"private\n!keep/ok\n")
        self.write("private/hidden")
        self.write("keep/ok")
        original = os.open
        def audit(path, *args, **kwargs):
            self.assertNotIn(path, {"private", "hidden"})
            return original(path, *args, **kwargs)
        with patch("buildwhy.context.os.open", audit):
            m, _, _ = self.scan()
        self.assertNotIn("private", m)


class SelectSourceTest(unittest.TestCase):
    def setUp(self):
        self.paths = dict.fromkeys(["src", "src/a.py", "src/a.md", "src/d",
                                    "src/d/x.py", "app.py", "dir.py", "dir.py/f",
                                    "arr[0].txt", "雪🐍.py", "app10", "app2", "appF",
                                    "hom.txt", "home.md"], "x")

    def test_all_and_absolute_paths(self):
        self.assertEqual(select_sources(self.paths, ["."]), self.paths)
        self.assertEqual(select_sources(self.paths, ["/src/../app.py"]), {"app.py": "x"})
        self.assertEqual(select_sources(self.paths, ["../../app.py"]), {"app.py": "x"})

    def test_copy_directory_recursion_and_glob_anchors(self):
        result = set(select_sources(self.paths, ["*.py"]))
        self.assertEqual(result, {"app.py", "dir.py", "dir.py/f", "雪🐍.py"})
        self.assertEqual(set(select_sources(self.paths, ["src/*.py"])), {"src/a.py"})
        self.assertEqual(set(select_sources(self.paths, ["src/d", "src/d/*"])), {"src/d", "src/d/x.py"})

    def test_charclasses_escaping_and_unicode(self):
        for pattern, matches in [("arr[[]0].txt", {"arr[0].txt"}), ("app[0-9]", {"app2"}),
                                 ("app[^0-9]", {"appF"}), ("雪?.py", {"雪🐍.py"}),
                                 (r"arr\[0].txt", {"arr[0].txt"})]:
            self.assertEqual(set(select_sources(self.paths, [pattern])), matches, pattern)

    def test_exclude_patterns_relative_to_matched_directory(self):
        got = set(select_sources(self.paths, ["src"], ["*.md", "d"]))
        self.assertEqual(got, {"src", "src/a.py"})
        got = set(select_sources(self.paths, ["src"], ["**/*.py"]))
        self.assertEqual(got, {"src", "src/a.md", "src/d"})
        got = set(select_sources(self.paths, ["hom*"], ["*.txt"]))
        self.assertEqual(got, {"home.md"})

    def test_exclude_inactive_parent_exception(self):
        got = select_sources(self.paths, ["."], ["src/a.py", "!src"])
        self.assertNotIn("src/a.py", got)
        self.assertIn("src/d/x.py", got)

    def test_multiple_sources_reinclude_if_one_source_allows(self):
        got = set(select_sources(self.paths, ["src", "src/d/x.py"], ["d"]))
        self.assertIn("src/d/x.py", got)

    def test_unmatched_glob_and_deterministic_order(self):
        self.assertEqual(select_sources(self.paths, ["absent*"]), {})
        self.assertEqual(list(select_sources(self.paths, ["."])), sorted(self.paths))

    def test_small_component_globs_against_independent_oracle(self):
        # Enumerate the shared syntax of fnmatch/Go filepath.Match, one component.
        names = {"".join(seq): "d" for n in (1, 2, 3) for seq in product("abc", repeat=n)}
        for n in (1, 2, 3):
            for seq in product(("a", "b", "[ac]", "*", "?"), repeat=n):
                pattern = "".join(seq)
                self.assertEqual(set(select_sources(names, [pattern])),
                                 {name for name in names if fnmatch.fnmatchcase(name, pattern)}, pattern)

    def test_fuzz_literal_and_bad_patterns(self):
        with self.assertRaises(ValueError):
            select_sources(self.paths, ["app["])
        with self.assertRaises(ValueError):
            select_sources(self.paths, ["."], ["a**b/secret"])
        # A regex translation using repeated greedy .* can take exponential time.
        self.assertEqual(select_sources({"a" * 220: "x"}, ["*a" * 100 + "b"]), {})
