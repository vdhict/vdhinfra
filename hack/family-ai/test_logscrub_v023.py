"""tsk-2026-12-23-502: the v0.23.6 test-profile log scrub drops user message text from every log record.

Run: python3 -m unittest hack/family-ai/test_logscrub_v023.py
"""
import logging
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRUB = Path(os.environ.get("LOGSCRUB_V023_FILE", ROOT / "kubernetes/main/apps/family-ai/hermes/components"
                            "/logscrub-v023/logscrub_sitecustomize.py"))
SENTENCE = "paarse giraf telt kwartjes zq7"


class Records(unittest.TestCase):
    def render(self, fmt, *args, name="x"):
        before = logging.getLogRecordFactory()
        try:
            exec(compile(SCRUB.read_text(), str(SCRUB), "exec"), {"__name__": "scrub"})
            return logging.getLogRecordFactory()(name, logging.INFO, "f", 1, fmt, args, None).getMessage()
        finally:
            logging.setLogRecordFactory(before)

    def test_inbound_message(self):
        for quoted in (SENTENCE, "it's " + SENTENCE, 'zeg "hoi" ' + SENTENCE):
            out = self.render("inbound message: platform=%s user=%s chat=%s msg=%r reply_to_id=%s reply_to_text=%r",
                              "webhook", "u", "c", quoted, None, SENTENCE)
            self.assertNotIn("giraf", out)
            self.assertIn("inbound message: platform=webhook", out)

    def test_conversation_turn_under_any_logger_name(self):
        out = self.render("conversation turn: history=%d msg=%r", 3, SENTENCE,
                          name="hermes_agent.agent.renamed_turn_module")
        self.assertNotIn("giraf", out)
        self.assertIn("history=3", out)

    def test_webhook_reply(self):
        out = self.render("[webhook] Response for %s: %s", "webhook:p:1", "Je zei: " + SENTENCE)
        self.assertEqual(out, "[webhook] Response for webhook:p:1: [redacted]")

    def test_length_only_lines_stay(self):
        out = self.render("[webhook] Response for %s (%d chars)", "webhook:p:1", 42)
        self.assertEqual(out, "[webhook] Response for webhook:p:1 (42 chars)")


if __name__ == "__main__":
    unittest.main()
