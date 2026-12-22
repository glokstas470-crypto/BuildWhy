import io
import json
import unittest
from unittest.mock import patch

from buildwhy.progress import parse_progress


def dg(num):
    return f"sha256:{num:064x}"


class BuildkitProgressTests(unittest.TestCase):
    def test_coalesces_updates_and_never_retains_raw_data(self):
        secret = "sensitive-data-sentinel"
        records = [{"vertexes": [
            {"digest": dg(1), "name": secret, "started": "2025-07-15T08:00:00Z"},
            {"digest": dg(2), "name": secret, "cached": True},
            {"digest": dg(3), "cached": True, "skipped": True},
            {"digest": dg(4), "completed": "2025-07-15T08:00:00Z", "error": secret},
            {"digest": dg(5)},
        ]}, {"logs": [{"vertex": dg(1), "data": secret}]},
            {"statuses": [{"id": secret, "completed": "2025-07-15T09:00:00Z"}]},
            {"warnings": [{"short": secret}]},
            {"vertexes": [{"digest": dg(1), "completed": "2025-07-15T08:00:02Z"},
                          {"digest": dg(3), "cached": True}]}]
        summary = parse_progress(io.StringIO("\n".join(json.dumps(r) for r in records)))
        self.assertEqual(summary, dict(vertices=5, unknown=1, completed_without_cached=1, cached=1,
                                       skipped=1, failed=1, unrecognized_records=0))
        self.assertNotIn(secret, str(summary))
        self.assertNotIn(dg(1), str(summary))

    def test_indented_buildkit_envelopes_noise_and_log_only(self):
        envelope = {"vertexes": [{"digest": dg(9), "cached": True}]}
        s = parse_progress(io.StringIO("trailing/noisy exporter diagnostic\n" +
                                       json.dumps(envelope, indent=2) + "\n" +
                                       json.dumps({"logs": []}, indent=2)))
        self.assertEqual(s["cached"], 1)
        self.assertEqual(s["unrecognized_records"], 1)
        self.assertEqual(parse_progress(io.StringIO('{"logs":[]}'))["vertices"], 0)

    def test_counts_malformed_skips_false_cache_tag(self):
        event = {"vertexes": [{"digest": dg(5), "cached": "true"},
                              None, {"digest": "bad"}]}
        s = parse_progress(io.StringIO(json.dumps(event) + "\n" + 'null\n{"statuses": 1}'))
        self.assertEqual(s["cached"], 0)
        self.assertEqual(s["unknown"], 1)
        self.assertEqual(s["unrecognized_records"], 4)

    def test_rejects_wholly_unrecognized_and_oversized_streams(self):
        for raw in ("", "plain build output", "[]\n", '{"status":"started"}'):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "SolveStatus"):
                parse_progress(io.StringIO(raw))
        with patch("buildwhy.progress._MAX_RECORD", 20):
            with self.assertRaisesRegex(ValueError, "record size"):
                parse_progress(io.StringIO("x" * 21))
            with self.assertRaisesRegex(ValueError, "record size"):
                parse_progress(io.StringIO('{\n  "logs": [\n    1,\n    2\n  ]\n}'))
        with patch("buildwhy.progress._MAX_STREAM", 18):
            with self.assertRaisesRegex(ValueError, "stream size"):
                parse_progress(io.StringIO('{"logs":[]}\n{"logs":[]}\n'))
        with patch("buildwhy.progress._MAX_VERTICES", 0):
            with self.assertRaisesRegex(ValueError, "vertex limit"):
                parse_progress(io.StringIO(json.dumps({"vertexes": [{"digest": dg(0)}]})))


if __name__ == "__main__":
    unittest.main()
