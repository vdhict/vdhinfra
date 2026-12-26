"""tsk-2026-12-23-502: the v0.23.6 test-profile log scrub drops user message text from every log record.

Run: python3 -m unittest hack/family-ai/test_logscrub_v023.py
"""
import logging
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_logscrub as base

ROOT = Path(__file__).resolve().parents[2]
SCRUB = Path(os.environ.get("LOGSCRUB_V023_FILE", ROOT / "kubernetes/main/apps/family-ai/hermes/components"
                            "/logscrub-v023/logscrub_sitecustomize.py"))
PIN = Path.home() / "Code/pka-wires/_toolchains/hermes-agent-v0.23.6"
SENTENCE = "paarse giraf telt kwartjes zq7"


class Records(unittest.TestCase):
    def render(self, fmt, *args, name="x", exc_info=None, stack_info=None):
        before = logging.getLogRecordFactory()
        try:
            exec(compile(SCRUB.read_text(), str(SCRUB), "exec"), {"__name__": "scrub"})
            record = logging.getLogRecordFactory()(name, logging.INFO, "f", 1, fmt, args, exc_info, sinfo=stack_info)
            return logging.Formatter().format(record)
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

    # same rules as base/: run the base tests for them against this copy
    test_exception_arguments = base.Records.test_exception_arguments
    test_response_status = base.Records.test_response_status
    test_os_error = base.Records.test_os_error
    test_bad_exception_and_arguments = base.Records.test_bad_exception_and_arguments
    test_traceback_and_stack = base.Records.test_traceback_and_stack
    test_retry_tail_on_other_errors = base.Records.test_retry_tail_on_other_errors
    test_model_error_text = base.Records.test_model_error_text
    test_stream_died_text = base.Records.test_stream_died_text
    test_other_model_call_lines = base.Records.test_other_model_call_lines
    test_image_and_vision_prompts = base.Records.test_image_and_vision_prompts
    test_query_quote_cut_by_error_marker = base.Records.test_query_quote_cut_by_error_marker
    test_error_without_status_code = base.Records.test_error_without_status_code

    def test_printed_lines_without_status_code(self):
        with mock.patch.object(base, "SCRUB", SCRUB):
            base.Records.test_printed_lines_without_status_code(self)

    def test_printed_status_lines(self):
        with mock.patch.object(base, "SCRUB", SCRUB):
            base.Records.test_printed_status_lines(self)


@unittest.skipUnless((PIN / ".venv/bin/python").exists(), "pinned Hermes v0.23.6 checkout with .venv required")
class Gateway(unittest.TestCase):
    turn = base.Gateway.turn
    test_model_error_that_echoes_the_question = base.Gateway.test_model_error_that_echoes_the_question
    test_error_in_the_middle_of_the_stream = base.Gateway.test_error_in_the_middle_of_the_stream

    def setUp(self):
        patch = mock.patch.multiple(base, SCRUB=SCRUB, PIN=PIN)
        patch.start()
        self.addCleanup(patch.stop)


if __name__ == "__main__":
    unittest.main()
