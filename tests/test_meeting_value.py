import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from team_harness import meeting_value as value
from team_harness.meeting_brief import rank, read


class MeetingTests(unittest.TestCase):
    def test_discovery_and_decision(self):
        packet = {"meeting": "M", "as_of": "2026-12-13", "facts": {"F": "test"}}

        def model(name, prompt, schema, restricted):
            self.assertTrue(restricted)
            if "items" in schema["properties"]:
                return {"items": json.dumps(["sample"])}
            return dict(item1="I1", fact1="F", action1="不处理", reason1="resolved",
                        decision_owner1="team", first_check1="none")

        result = rank(value.discover(packet, "test", model), "test", model)
        self.assertEqual(result["ranking"][0]["action"], "不处理")
        with self.assertRaises(ValueError):
            value.discover({**packet, "order": []}, "test", model)

    def test_review_and_scope(self):
        brief = {"meeting": "M", "packet_sha256": "abc", "ranking": [{"item": "A", "action": "立即处理"}]}
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            case = value.feedback(folder, brief, "A", "不处理", "", "")
            self.assertFalse(value.replay(brief, read(case))["matches"])
            with self.assertRaises(ValueError):
                value.approve(folder, case, "x", "2026-01-01", "2026-12-31")
            case = value.feedback(folder, brief, "A", "不处理", "无影响", "已恢复")
            self.assertFalse(value.active_rules(folder, "x", "2026-06-01"))
            value.approve(folder, case, "x", "2026-01-01", "2026-12-31")
            self.assertTrue(value.active_rules(folder, "x", "2026-06-01"))
            self.assertFalse(value.active_rules(folder, "x", "2027-01-01"))
            self.assertFalse(value.active_rules(folder, "y", "2026-06-01"))
