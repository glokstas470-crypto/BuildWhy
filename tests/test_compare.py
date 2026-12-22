import copy
import hashlib
import json
import unittest

from buildwhy.compare import compare_snapshots, format_report


def h(text):
    return hashlib.sha256(text.encode()).hexdigest()


def op(tag, line, identity="", deps=(), inputs=None, args=()):
    return {"op": tag, "line": line, "digest": h(tag+identity), "deps": list(deps),
            "args": list(args), "inputs": inputs or {}, "opaque": [],
            "sources": [], "excludes": []}


def stage(index, name, *ops, base=None):
    return {"id": name, "index": index, "base_stage": base, "instructions": list(ops)}


def snap(*stages, **kwargs):
    return dict(schema_version=1, stages=list(stages), ignore_digest="", warnings=[],
                parameters={}, progress=None, target=None) | kwargs


class CompareTests(unittest.TestCase):
    def model(self):
        return snap(
            stage(0, "irrelevant", op("FROM", 1), op("COPY", 2, inputs={"unused": h("one")})),
            stage(1, "src", op("FROM", 3), op("COPY", 4, inputs={"main": h("v1")})),
            stage(2, "assets", op("FROM", 5), op("ADD", 6, inputs={"logo": h("a")})),
            stage(3, "package", op("FROM", 7, deps=["src"]),
                  op("COPY", 8, deps=["assets"]), base="src"),
            stage(4, "other", op("FROM", 9), op("RUN", 10)), target="package")

    def test_independent_branches_and_target_reachability(self):
        a = self.model()
        b = copy.deepcopy(a)
        for stage_idx in (0, 1, 2):
            inputs = b["stages"][stage_idx]["instructions"][1]["inputs"]
            inputs[next(iter(inputs))] = h("revision")
        r = compare_snapshots(a, b)
        self.assertEqual(r["status"], "changes_detected")
        self.assertEqual([f["stage"] for f in r["first_changes"]], ["src", "assets"])
        self.assertEqual(r["affected_stages"], ["src", "assets", "package"])
        self.assertIn("logo", format_report(r))
        self.assertNotIn("unused", json.dumps(r))

    def test_file_diffs_and_remapped_instruction_lines(self):
        a = self.model()
        inputs = a["stages"][1]["instructions"][1]["inputs"]
        inputs["gone"] = h("gone")
        b = copy.deepcopy(a)
        ops = b["stages"][1]["instructions"]
        ops[1]["line"] = 5
        ops[1]["inputs"] = {"main": h("new"), "fresh": h("new")}
        ops.insert(1, op("RUN", 4, "new setup"))
        r = compare_snapshots(a, b)
        self.assertEqual([f["kind"] for f in r["findings"]],
                         ["instruction_added", "local_inputs_changed"])
        self.assertEqual(r["findings"][1]["files"], {"added": ["fresh"], "removed": ["gone"],
                                                       "changed": ["main"]})
        self.assertEqual(r["first_changes"][0]["line"], 4)
        self.assertEqual(r["findings"][1]["line"], 5)

    def test_unreachable_or_unused_param_is_not_claimed(self):
        a = self.model()
        b = copy.deepcopy(a)
        b["stages"][0]["instructions"][1]["inputs"]["unused"] = h("updated")
        b["parameters"]["arg:UNUSED"] = h("no")
        b["ignore_digest"] = h("comments only")
        r = compare_snapshots(a, b)
        self.assertEqual(r["status"], "no_observed_change")
        self.assertEqual(r["affected_stages"], [])
        self.assertEqual(r["parameter_changes"][0]["relevance"], "no_reference_identified")
        self.assertTrue(r["ignore_rules_changed"])

    def test_build_parameters_no_raw_values_or_digests_reported(self):
        a = self.model()
        b = copy.deepcopy(a)
        for s in [a, b]:
            s["stages"][1]["instructions"][0]["args"] = ["FROM_IMG"]
        b["parameters"] = {"arg:FROM_IMG": h("new secret"), "platform": h("linux/arm64")}
        r = compare_snapshots(a, b)
        self.assertEqual(r["status"], "changes_detected")
        self.assertEqual(r["parameter_changes"][0]["stages"], ["src"])
        self.assertIn("package", r["affected_stages"])
        for forbidden in ("new secret", h("new secret"), "linux/arm64"):
            self.assertNotIn(forbidden, json.dumps(r))

    def test_declaration_is_not_a_use_and_scope_crosses_only_from(self):
        a = snap(stage(0, "base", op("FROM", 1), op("ARG", 2, args=["MY_ARG"])),
                 stage(1, "other", op("FROM", 3), op("COPY", 4, deps=["base"]), op("RUN", 5)),
                 stage(2, "derived", op("FROM", 6, deps=["base"]), op("RUN", 7), base="base"),
                 stage(3, "final", op("FROM", 8), op("COPY", 9, deps=["other", "derived"])))
        b = copy.deepcopy(a)
        b["parameters"]["arg:MY_ARG"] = h("changed")
        r = compare_snapshots(a, b)
        self.assertEqual(r["affected_stages"], ["derived", "final"])
        self.assertEqual(r["parameter_changes"][0]["candidate_uses"], [
            {"stage": "derived", "line": 7, "op": "RUN", "evidence": "possible_run_environment"}])
        a["target"] = b["target"] = "other"
        r = compare_snapshots(a, b)
        self.assertEqual(r["status"], "no_observed_change")
        self.assertEqual(r["affected_stages"], [])
        self.assertEqual(r["parameter_changes"][0]["relevance"], "declared_without_modeled_use")

    def test_untrusted_terminal_and_json_are_bounded(self):
        a = self.model()
        b = copy.deepcopy(a)
        path = "new\n::warning::\x1b[2J\u202e.txt"
        inputs = b["stages"][1]["instructions"][1]["inputs"]
        inputs.update({path: h("x")})
        r = compare_snapshots(a, b)
        out = format_report(r)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\n::warning::", out)
        self.assertNotIn("\u202e", out)
        self.assertIn("\\u001b", out)
        b["warnings"] = ["inject\n::warning::SECRET"]
        inputs.update({f"f{i:05}": h("x") for i in range(10_000)})
        r = compare_snapshots(a, b)
        self.assertGreater(r["findings"][0]["file_counts"]["added"], 10000)
        self.assertLessEqual(len(r["findings"][0]["files"]["added"]), 40)
        self.assertLess(len(format_report(r)), 3000)
        self.assertNotIn("SECRET", json.dumps(r))

    def test_human_paths_readable_but_invisible_controls_escaped(self):
        a = self.model()
        b = copy.deepcopy(a)
        path = "страница-東京-\u2066☕.html"
        b["stages"][1]["instructions"][1]["inputs"][path] = h("page")
        text = format_report(compare_snapshots(a, b))
        self.assertIn("страница-東京-", text)
        self.assertIn("☕.html", text)
        self.assertNotIn("\u2066", text)
        self.assertIn("\\u2066", text)

    def test_unknown_domain_target_or_malformed_rejected(self):
        a = self.model()
        for edit in [
            lambda s: s.update(schema_version=True),
            lambda s: s.update(fingerprint_domain="hmac-sha256-v1:" + "a"*64),
            lambda s: s.update(target="not_present"),
            lambda s: s.update(parameters={"arg:x\nspoof": h("x")}),
            lambda s: s["stages"][0].update(base_stage=[]),
            lambda s: s["stages"][0]["instructions"][0].update(op="FROM\nspoof"),
            lambda s: s["stages"][0]["instructions"][0].update(deps=["package"]),
            lambda s: s["stages"][1]["instructions"][1].update(inputs={"../../../x": h("x")}),
            lambda s: s.update(progress={"cached": 1}),
        ]:
            b = copy.deepcopy(a)
            edit(b)
            with self.subTest(b=b), self.assertRaises(ValueError):
                compare_snapshots(a, b)
        r = compare_snapshots(a, self.model() | {"target": None})
        self.assertEqual(r["status"], "target_changed")
        self.assertEqual(r["findings"], [])

    def test_coverage_gives_specific_line_without_echoing_snapshot_strings(self):
        a = self.model()
        a["stages"][1]["instructions"][1]["opaque"] = ["variable-path", "NEVER_ECHO_PRIVATE"]
        r = compare_snapshots(a, a)
        self.assertIn("source path contains a variable", format_report(r))
        self.assertIn("COPY at line 4", format_report(r))
        self.assertNotIn("NEVER_ECHO_PRIVATE", json.dumps(r))

    def test_deleted_instructions_point_to_previous_location(self):
        a = self.model()
        a["stages"][1]["instructions"].append(op("RUN", 12))
        b = copy.deepcopy(a)
        b["stages"][1]["instructions"].pop()
        f = compare_snapshots(a, b)["findings"][0]
        self.assertEqual((f["kind"], f["line_source"], f["line"]),
                         ("instruction_removed", "old", 12))

    def test_rebound_numeric_dependency_even_if_instruction_hash_unchanged(self):
        a = self.model()
        b = copy.deepcopy(a)
        b["stages"][3]["instructions"][1]["deps"] = ["irrelevant"]
        r = compare_snapshots(a, b)
        self.assertIn("stage_dependency_changed", [f["kind"] for f in r["findings"]])

    def test_newly_reachable_stage_does_not_invent_file_additions(self):
        a = self.model()
        a["stages"][0]["instructions"][1]["inputs"] = {}
        b = copy.deepcopy(a)
        b["stages"][0]["instructions"][1]["inputs"] = {"active_now": h("same bytes")}
        b["stages"][3]["instructions"][1]["deps"].append("irrelevant")
        r = compare_snapshots(a, b)
        self.assertEqual([f["kind"] for f in r["findings"]],
                         ["stage_newly_reachable", "stage_dependency_changed"])
        self.assertNotIn("active_now", json.dumps(r))

    def test_progress_is_aggregate_not_a_cause_and_extras_never_copied(self):
        a = self.model()
        b = copy.deepcopy(a)
        b["progress"] = {"vertices": 1, "unknown": 0, "cached": 1, "skipped": 0,
                         "failed": 0, "completed_without_cached": 0,
                         "unrecognized_records": 0, "name": "fake private build command"}
        r = compare_snapshots(a, b)
        self.assertEqual(r["status"], "no_observed_change")
        self.assertEqual(r["progress"]["new"]["cached"], 1)
        self.assertNotIn("private", json.dumps(r))


if __name__ == "__main__":
    unittest.main()
