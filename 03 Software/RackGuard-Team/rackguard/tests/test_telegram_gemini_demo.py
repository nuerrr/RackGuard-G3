"""Regression checks for the read-only Telegram demo and its Gemini replies."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import requests

RUNTIME = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RUNTIME), str(RUNTIME / "rackguard/backend/rules")]
import agent
import telegram_gemini_demo as demo


class TelegramDemoTest(unittest.TestCase):
    def test_only_new_addressed_read_only_requests(self):
        ask = Mock(return_value="A demo reply.")
        message = {"chat": {"id": -123}, "date": 22, "text": "/ask@TestBot What does RackGuard do?"}
        self.assertEqual(demo.demo_reply(message, "testbot", "-123", 22, ask), "A demo reply.")
        ask.assert_called_once_with("What does RackGuard do?")
        for change in (
            {"date": 21}, {"chat": {"id": -456}}, {"text": "/ask@OtherBot Hi"},
            {"text": "/ask Hi"}, {"text": "/mode@TestBot full"},
        ):
            self.assertIsNone(demo.demo_reply({**message, **change}, "testbot", "-123", 22, ask))
        ask.assert_called_once()

    def test_status_and_procedures_never_call_gemini(self):
        ask = Mock()
        message = {"chat": {"id": -123}, "date": 22}
        for command in ("/status@TestBot", "/steps@TestBot fan"):
            self.assertTrue(demo.demo_reply({**message, "text": command}, "testbot", "-123", 22, ask))
        ask.assert_not_called()

    def test_retries_chinese_reply_to_english(self):
        replies = [{"calls": [], "text": "風扇停止"}, {"calls": [], "text": "**Check** the fan."}]
        with patch.object(agent, "enabled", return_value=True), patch.object(agent, "allow_call", return_value=True):
            with patch.object(agent, "call_model", side_effect=replies) as model:
                answer, proposals = agent.ask("What should I check?", [], {}, tool_names=set())
        self.assertEqual(answer, "Check the fan.")
        self.assertEqual(proposals, [])
        self.assertIn("Retry in English", model.call_args.args[0])

    def test_arabic_keeps_product_name(self):
        reply = {"calls": [], "text": "RackGuard بيراقب الحرارة والمراوح."}
        with patch.object(agent, "enabled", return_value=True), patch.object(agent, "allow_call", return_value=True):
            with patch.object(agent, "call_model", return_value=reply) as model:
                answer, _ = agent.ask("اشرح بالمصري", [], {})
        self.assertEqual(answer, reply["text"])
        self.assertIn("Egyptian Arabic", model.call_args.args[0])

    def test_gemini_retries_503_once_but_does_not_retry_401(self):
        unavailable = requests.Response()
        unavailable.status_code = 503
        accepted = requests.Response()
        accepted.status_code = 200
        accepted._content = b'{"ok":true}'
        rejected = requests.Response()
        rejected.status_code = 401
        with patch.object(agent, "PROVIDER", "gemini"), patch.object(agent.time, "sleep"):
            with patch.object(agent.requests, "post", side_effect=[unavailable, accepted]) as post:
                self.assertEqual(agent.post_json("https://example.test", {}, {}), {"ok": True})
                self.assertEqual(post.call_count, 2)
            with patch.object(agent.requests, "post", return_value=rejected) as post:
                with self.assertRaises(requests.HTTPError):
                    agent.post_json("https://example.test", {}, {})
                post.assert_called_once()
