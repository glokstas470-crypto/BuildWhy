import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from buildwhy.dockerfile import parse_dockerfile


def steps(text):
    return [s for st in parse_dockerfile(text)["stages"] for s in st["instructions"]]


class DockerfileTests(unittest.TestCase):
    def test_multistage_graph_and_unknown_context(self):
        model = parse_dockerfile("""FROM alpine AS Tool
RUN make
FROM tool AS base
COPY data /app/
FROM scratch
COPY --from=0 /bin/tool /usr/bin/
COPY --from=BASE /app/ /app/
COPY --from=external:latest /data /data
RUN --mount=from=Tool,target=/a --mount=type=bind,from=1,target=/b true
""")
        a, b, c = model["stages"]
        self.assertEqual([a["id"], b["id"], c["id"]], ["tool", "base", "2"])
        self.assertEqual(b["base_stage"], "tool")
        self.assertEqual(b["instructions"][0]["deps"], ["tool"])
        self.assertEqual([s["deps"] for s in c["instructions"]], [[], ["tool"], ["base"], [], ["tool", "base"]])
        self.assertIn("external-or-unresolved-stage", c["instructions"][3]["opaque"])
        self.assertTrue(all(not s["sources"] for s in c["instructions"]))

    def test_copy_forms_and_globs(self):
        model = steps('FROM scratch\n'
                      'COPY --chown=123:456 --chmod=0644 --exclude=*.tmp --exclude=**/gen *.py /src/\n'
                      'COPY ["sub/with spaces", "/app/"]\n'
                      'ADD /src ./config.yaml ../docs/ /code/\n'
                      'COPY [ab]*.txt .\n'
                      'COPY . /app/\n')
        self.assertEqual([s["sources"] for s in model], [[], ["*.py"], ["sub/with spaces"],
                         ["src", "config.yaml", "docs"], ["[ab]*.txt"], ["."]])
        self.assertEqual(model[1]["excludes"], ["*.tmp", "**/gen"])

    def test_source_subset_only(self):
        src = ('FROM scratch\nADD https://example.invalid/secret?tok=AAA ok /tmp/\n'
               'ADD git@example.invalid:org/private.git /git/\n'
               'COPY --from=$TARGET . .\nCOPY --unknown=SENSITIVE . .\n'
               'COPY --exclude=$IGNORED . .\nCOPY $DIR/file plain /\n'
               'COPY --parents a/./b /\nCOPY --link . /\n'
               'COPY "space name" /\nCOPY ["bad", 10, "/"]\n')
        ops = steps(src)
        self.assertEqual([s["sources"] for s in ops], [[], ["ok"], [], [], [], [], ["plain"], [], ["."], [], []])
        self.assertIn("independent-link-layer", ops[8]["opaque"])
        body = json.dumps(ops)
        for secret in ("example.invalid", "AAA", "private.git", "TARGET", "SENSITIVE", "IGNORED", "DIR"):
            self.assertNotIn(secret, body)

    def test_global_args_scope_and_defaults(self):
        template = ('ARG UNUSED={unused}\nARG ENGINE={engine}\nARG BASE=img:$ENGINE\n'
                    'FROM $BASE AS tool\nFROM scratch\nARG ENGINE\n')
        a = steps(template.format(unused="A", engine="X"))
        b = steps(template.format(unused="B", engine="X"))
        c = steps(template.format(unused="B", engine="Y"))
        self.assertEqual(a, b)
        self.assertEqual(a[0]["args"], ["BASE", "ENGINE"])
        self.assertNotEqual(a[0]["digest"], c[0]["digest"])
        self.assertEqual(a[1]["digest"], c[1]["digest"])
        self.assertNotEqual(a[2]["digest"], c[2]["digest"])
        self.assertEqual(a[2]["args"], ["ENGINE"])

    def test_stage_arg_names_do_not_include_defaults(self):
        ins = steps('FROM --platform=$BUILDPLATFORM scratch\nARG ONE="very private" TWO=secret\n')
        self.assertEqual(ins[0]["args"], ["BUILDPLATFORM"])
        self.assertEqual(ins[1]["args"], ["ONE", "TWO"])
        self.assertNotIn("private", json.dumps(ins))
        self.assertNotIn("secret", json.dumps(ins))

    def test_frontend_directives_and_comments(self):
        base = "# syntax=docker/dockerfile:1\n# escape=`\nFROM scratch\nCOPY a `\n  b /dst/\n"
        a = steps(base)
        b = steps(base.replace(":1\n", ":1.7\n"))
        self.assertEqual(a[1]["sources"], ["a", "b"])
        self.assertNotEqual(a[0]["digest"], b[0]["digest"])
        self.assertEqual(a[1]["digest"], b[1]["digest"])
        a = steps("# comment\n# syntax=untrusted/frontend\nFROM scratch\n")
        self.assertEqual(a[0]["digest"], steps("FROM scratch\n")[0]["digest"])

    def test_continuations_remove_comments_and_blank_lines(self):
        src = "FROM scratch\nCOPY aa \\\n# private\n\n bb /\nrun echo hi # inline text\n"
        output = steps(src)
        self.assertEqual(output[1]["sources"], ["aa", "bb"])
        self.assertEqual(output[2]["line"], 6)
        self.assertEqual(output[1]["digest"], steps("FROM scratch\nCOPY aa  bb /\n")[1]["digest"])
        self.assertNotEqual(output[2]["digest"], steps("FROM scratch\nRUN echo hi\n")[1]["digest"])

    def test_multiple_heredocs_preserve_semantics_not_content(self):
        src = ("FROM scratch\nCOPY <<-'A' <<B /tmp/\n\tFROM fake AS do_not_retain\n"
               "\tA\nCOPY secretfile /must-not-be-modeled\nB\nCOPY good /\n")
        a = steps(src)
        b = steps(src.replace("secretfile", "private"))
        self.assertEqual(len(a), 3)
        self.assertEqual(a[1]["sources"], [])
        self.assertIn("heredoc", a[1]["opaque"])
        self.assertEqual(a[2]["sources"], ["good"])
        self.assertEqual(a[2]["line"], 7)
        self.assertNotEqual(a[1]["digest"], b[1]["digest"])
        for value in ("do_not_retain", "secretfile", "must-not-be-modeled"):
            self.assertNotIn(value, json.dumps(a))

    def test_json_and_quoted_heredoc_are_not_openers(self):
        a = steps("FROM scratch\nRUN echo '<<BAD'\nRUN [\"echo\", \"<<STOP\"]\nCOPY good /\n")
        self.assertEqual(len(a), 4)
        self.assertNotIn("heredoc", a[1]["opaque"])
        self.assertEqual(a[-1]["sources"], ["good"])

    def test_leading_shell_test_is_not_json_and_cannot_expose_heredoc(self):
        src = "FROM scratch\nRUN [ -e /tmp ] && cat <<STOP\nCOPY private /foo\nSTOP\nCOPY public /\n"
        ops = steps(src)
        self.assertEqual([s["op"] for s in ops], ["FROM", "RUN", "COPY"])
        self.assertNotIn("private", json.dumps(ops))

    def test_nested_onbuild_heredoc_is_not_parsed_as_dockerfile(self):
        a = steps("FROM scratch\nONBUILD RUN cat <<END\nFROM fake\nEND\nCOPY ok /\n")
        self.assertEqual([s["op"] for s in a], ["FROM", "ONBUILD", "COPY"])
        self.assertIn("onbuild-trigger", a[1]["opaque"])

    def test_nonlocal_and_incomplete_graph(self):
        model = parse_dockerfile("FROM scratch AS here\nCOPY --from=external /foo /\n"
                                 "COPY --from=another:latest /foo /\nRUN --mount=type=secret,id=tsecrettoken true\n"
                                 "RUN --mount=type=some_secret_mount,target=/private true\nFROM scratch AS later\n")
        ops = model["stages"][0]["instructions"]
        self.assertFalse(ops[1]["deps"])
        self.assertFalse(ops[2]["deps"])
        self.assertIn("mount-secret", ops[3]["opaque"])
        self.assertIn("unsupported-mount", ops[4]["opaque"])
        self.assertNotIn("tsecrettoken", json.dumps(model))
        self.assertNotIn("some_secret_mount", json.dumps(model))

    def test_forward_stage_edges_fail_closed(self):
        for instr in ("COPY --from=future /x /", "COPY --from=1 /x /",
                      "RUN --mount=type=bind,from=future,target=/x true"):
            with self.subTest(instr=instr), self.assertRaisesRegex(ValueError, "forward stage reference at line 2"):
                parse_dockerfile("FROM scratch\n" + instr + "\nFROM scratch AS future")
        for instr in ("COPY --from=here /x /", "RUN --mount=from=0,target=/x true"):
            with self.subTest(instr=instr), self.assertRaisesRegex(ValueError, "circular stage"):
                parse_dockerfile("FROM alpine AS here\n" + instr)

    def test_explicit_refs_require_scope_track_shadow_and_do_not_attribute_literals(self):
        model = parse_dockerfile(
            "FROM scratch AS parent\nARG MODE\nCOPY --chmod=$MODE app /dest/\n"
            "WORKDIR /build/${MODE}\nENV OLD=$MODE MODE=constant\n"
            "FROM parent AS child\nCOPY --chmod=$MODE app /dest/\n"
            "FROM scratch AS independent\nCOPY --from=parent /app /app\nWORKDIR /$MODE\n"
            "ARG TAG\nLABEL a='$TAG' b=\\$TAG\nENV NEXT=\"$TAG\"\nCOPY $TAG /data\n")
        ops = [x for s in model["stages"] for x in s["instructions"]]
        self.assertEqual([o["args"] for o in ops], [
            [], ["MODE"], ["MODE"], ["MODE"], ["MODE"],
            [], [], [], [], [], ["TAG"], [], ["TAG"], ["TAG"]
        ])
        self.assertNotIn("constant", json.dumps(model))

    def test_copy_mode_candidate_through_actual_cli(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            ctx = work / "ctx"
            ctx.mkdir()
            (ctx / "Dockerfile").write_text("FROM scratch\nARG MODE\nENV OTHER=fixed\n"
                                            "COPY --chmod=$MODE app /app\nWORKDIR /$OTHER\n")
            (ctx / "app").write_text("file")
            def cli(*args):
                proc = subprocess.run([sys.executable, "-B", "-m", "buildwhy", *map(str, args)],
                                      cwd=root, capture_output=True, text=True, timeout=15)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return proc.stdout
            for value in ("644", "755"):
                cli("snapshot", "--context", ctx, "--output", work / value,
                    "--build-arg", "MODE=" + value, "--build-arg", "OTHER=" + value)
            data = json.loads(cli("compare", work / "644", work / "755", "--format", "json"))
            params = {p["name"]: p for p in data["parameter_changes"]}
            self.assertEqual(data["status"], "changes_detected")
            self.assertEqual(params["arg:MODE"]["candidate_uses"], [
                {"stage": "0", "op": "COPY", "line": 4, "evidence": "referenced_in_instruction"}])
            self.assertEqual(params["arg:OTHER"]["candidate_uses"], [])
            self.assertEqual(params["arg:OTHER"]["relevance"], "no_reference_identified")

    def test_errors_are_sanitized(self):
        for src in ["COPY badsecret /", "", "FROM scratch AS abc\nFROM scratch AS abc",
                    "ARG x=1", "FROM scratch AS badsecret@x", "FROM scratch\nCOPY <<badsecret /\n",
                    "# syntax=badsecret/frontend\nFROM scratch", "# escape=badsecret\nFROM scratch",
                    "FROM scratch\nCOPY badsecret " + "\\"]:
            with self.subTest(src=src), self.assertRaises(ValueError) as err:
                parse_dockerfile(src)
            self.assertNotIn("badsecret", str(err.exception))

    def test_privacy_bom_crlf_unknown_instructions(self):
        src = ("\ufeffFROM registry.invalid/private-image AS public\r\nUSERPASSWORD123 secret\r\n"
               "ENV APP_PASSWORD=reusable\r\nRUN curl -H 'Authorization: bearer secret' https://example.invalid/\r\n"
               "COPY [\"x\\u0007bad\", \"/\"]\r\n")
        a = parse_dockerfile(src)
        ops = a["stages"][0]["instructions"]
        self.assertEqual([s["op"] for s in ops], ["FROM", "UNKNOWN", "ENV", "RUN", "COPY"])
        self.assertFalse(ops[-1]["sources"])
        serialized = json.dumps(a)
        for value in ("registry.invalid", "USERPASSWORD123", "private-image", "APP_PASSWORD",
                      "reusable", "bearer", "example.invalid", "x\\u0007bad"):
            self.assertNotIn(value, serialized)
        for ins in ops:
            self.assertRegex(ins["digest"], r"^[a-f0-9]{64}$")
