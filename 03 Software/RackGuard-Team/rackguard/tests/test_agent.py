# Tests for the AI assistant: no network, the model is replaced by scripted answers in each provider's wire format.
import importlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "rules"), str(ROOT / "backend")]

import agent
import rules

ROLE_CHATS = {"TG_CHAT_HVAC": "200", "TG_CHAT_MANAGER": "300", "TG_CHAT_SYSADMIN": "500"}


class SyncThread:
    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


def msg(text, chat=100, user="noc1"):
    return {"message": {"text": text, "chat": {"id": chat}, "from": {"username": user}}}


class AgentTest(unittest.TestCase):
    def setUp(self):
        importlib.reload(agent)
        importlib.reload(rules)
        self.sent, self.requests = [], []
        self.now = 1_800_000_000
        for p in (patch.dict(os.environ, ROLE_CHATS),
                  patch.multiple(rules, TG_CHAT="100", write=lambda point: None, email=lambda text: None,
                                 EXPECTED_RACKS=("rack_01", "rack_02"),
                                 telegram=lambda text, buttons=None, chat=None, silent=False:
                                 self.sent.append(dict(text=text, buttons=buttons, chat=str(chat or "100"), silent=silent))),
                  patch.object(rules.threading, "Thread", SyncThread),
                  patch.object(rules.time, "time", lambda: self.now),
                  patch.object(rules, "flux_rows", side_effect=OSError("no influx"))):
            p.start()
            self.addCleanup(p.stop)
        rules.latest["rack_02"] = {"inlet_c": 27.6, "outlet_c": 35.0, "fan_rpm": 0, "backup_on": 1, "state": 1, "_t": self.now - 4}
        rules.latest["power"] = {"ac1_rpm": 0, "ac2_rpm": 2100, "supply_c": 18.0, "return_c": 24.0, "delta_c": 6.0,
                                 "mains_ok": 1, "_t": self.now - 3}

    def use(self, provider, answers):
        agent.PROVIDER, agent.API_KEY, agent.MODEL = provider, "test-key", "test-model"
        replies = iter(answers)

        def fake_post(url, headers, body):
            self.requests.append((url, headers, json.loads(json.dumps(body))))
            return next(replies)
        p = patch.object(agent, "post_json", fake_post)
        p.start()
        self.addCleanup(p.stop)

    def test_off_without_key_and_rest_still_works(self):
        rules.handle_telegram_update(msg("why is rack 2 hot?"))
        self.assertIn("not set up", self.sent[-1]["text"])
        rules.handle_telegram_update(msg("/status"))
        self.assertIn("rack_02", self.sent[-1]["text"])

    def test_gemini_reads_data_then_offers_a_confirm_button(self):
        rules.alert("rack_02:hot", "rack_02", True, "Rack 2 inlet above 27.0 C. Check airflow at Rack 2.")
        self.sent.clear()
        self.use("gemini", [
            {"candidates": [{"content": {"role": "model", "parts": [
                {"functionCall": {"name": "get_status", "args": {}}, "thoughtSignature": "sig1"}]}}]},
            {"candidates": [{"content": {"role": "model", "parts": [
                {"functionCall": {"name": "propose_action", "args": {"action": "ack", "alert": "rack_02:hot"}}}]}}]},
            {"candidates": [{"content": {"role": "model", "parts": [
                {"text": "Rack 2 inlet is 27.6 C at the time of the reading; its fan reads 0 RPM and the backup fan is on."}]}}]},
        ])
        rules.handle_telegram_update(msg("Which rack needs attention? acknowledge it"))
        reply = self.sent[-1]
        self.assertIn("27.6", reply["text"])
        self.assertEqual(reply["buttons"][0][0], "Confirm: Acknowledge rack_02:hot")
        url, headers, body = self.requests[1]
        self.assertIn("models/test-model:generateContent", url)
        self.assertEqual(headers["x-goog-api-key"], "test-key")
        self.assertEqual(body["contents"][1]["parts"][0]["thoughtSignature"], "sig1")      # model turn sent back as is
        status = body["contents"][2]["parts"][0]["functionResponse"]["response"]["result"]
        self.assertEqual(status["racks"]["rack_02"]["state"], "FAILOVER")
        self.assertNotIn("rack_02:hot", rules.acked)                                   # nothing done yet
        token = reply["buttons"][0][1].split("|")[1]
        rules.handle_telegram_update({"callback_query": {"message": {"chat": {"id": 100}}, "from": {"username": "noc1"},
                                                         "data": f"confirm|{token}"}})
        self.assertEqual(rules.acked["rack_02:hot"], "noc1 (via assistant)")
        rules.handle_telegram_update({"callback_query": {"message": {"chat": {"id": 100}}, "from": {"username": "noc1"},
                                                         "data": f"confirm|{token}"}})
        self.assertIn("expired", self.sent[-1]["text"])                                # a button works once

    def test_anthropic_tool_results_and_rights(self):
        self.use("anthropic", [
            {"content": [{"type": "tool_use", "id": "tu1", "name": "get_history",
                          "input": {"node": "rack_02", "field": "inlet_c", "minutes": 30}}]},
            {"content": [{"type": "tool_use", "id": "tu2", "name": "propose_action", "input": {"action": "cooling_full"}}]},
            {"content": [{"type": "text", "text": "There is no stored history right now."}]},
        ])
        rules.handle_telegram_update(msg("rack 2 trend? put cooling to full", chat=500, user="cap1"))
        url, headers, body = self.requests[1]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        result = body["messages"][2]["content"][0]
        self.assertEqual((result["type"], result["tool_use_id"]), ("tool_result", "tu1"))
        self.assertIn("error", json.loads(result["content"]))                          # InfluxDB down -> error, not a guess
        reply = self.sent[-1]
        self.assertIsNone(reply["buttons"])                                            # capacity chat may not change cooling
        self.assertIn("Not allowed from this chat: Cooling to full", reply["text"])

    def test_history_tool_refuses_unknown_names(self):
        self.assertEqual(rules.tool_history("rack_09", "inlet_c"), {"error": "unknown node or field"})
        self.assertEqual(rules.tool_history("rack_01", 'inlet_c") |> drop(', 10), {"error": "unknown node or field"})

    def test_incident_summary_with_and_without_ai(self):
        rules.alert("power:ac_off", "power", True, "No AC unit is running. Check both cooling units immediately.")
        self.assertEqual(rules.ai_jobs.qsize(), 1)
        self.sent.clear()
        rules.incident_summary("power:ac_off", "power", "No AC unit is running.")
        plain = [m for m in self.sent if m["text"].startswith("INCIDENT SUMMARY")]
        self.assertTrue(plain and all(m["silent"] for m in plain))
        self.assertIn("power now:", plain[0]["text"])
        self.use("gemini", [{"candidates": [{"content": {"role": "model", "parts": [
            {"text": "AC 1 reads 0 RPM, AC 2 2100 RPM.\nPossible cause: AC 1 stopped.\nCheck first: AC 1 power."}]}}]}] * 3)
        self.sent.clear()
        rules.incident_summary("power:ac_off", "power", "No AC unit is running.")
        self.assertIn("Possible cause: AC 1 stopped.", self.sent[0]["text"])

    def test_rate_limit_and_network_failure(self):
        self.use("gemini", [])
        agent.MAX_CALLS_PER_HOUR = 0
        rules.handle_telegram_update(msg("status?"))
        self.assertIn("hourly limit", self.sent[-1]["text"])
        agent.MAX_CALLS_PER_HOUR = 10
        with patch.object(agent, "post_json", side_effect=requests.ConnectionError()):
            rules.handle_telegram_update(msg("status?"))
        self.assertIn("cannot be reached", self.sent[-1]["text"])

    def test_handover(self):
        rules.alert("rack_02:fan", "rack_02", True, "Rack 2: primary fan fault.")
        rules.handle_telegram_update(msg("/handover"))
        text = self.sent[-1]["text"]
        self.assertIn("Shift hand-over", text)
        self.assertIn("Not acknowledged: rack_02:fan", text)

    def gemini_proposal(self, action, alert=""):
        args = {"action": action, **({"alert": alert} if alert else {})}
        return [{"candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": "propose_action", "args": args}}]}}]},
                {"candidates": [{"content": {"role": "model", "parts": [{"text": "Press Confirm if you agree."}]}}]}]

    def test_confirm_button_cannot_be_used_from_another_chat_or_without_rights(self):
        rules.alert("rack_02:hot", "rack_02", True, "Rack 2 inlet above 27.0 C.")
        self.use("gemini", self.gemini_proposal("ack", "rack_02:hot") + self.gemini_proposal("retest"))
        rules.handle_telegram_update(msg("acknowledge rack 2"))
        token = self.sent[-1]["buttons"][0][1].split("|")[1]
        press = lambda chat, data: rules.handle_telegram_update(
            {"callback_query": {"message": {"chat": {"id": chat}}, "from": {"username": "x"}, "data": data}})
        press(500, f"confirm|{token}")                                   # capacity chat replays the NOC's button
        self.assertIn("belongs to another chat", self.sent[-1]["text"])
        self.assertNotIn("rack_02:hot", rules.acked)
        n = len(self.sent)
        press(999, f"confirm|{token}")                                   # a chat that is not configured at all
        self.assertEqual(len(self.sent), n)
        press(500, "retest|")                                            # forged plain button without the right
        self.assertIn("Not allowed", self.sent[-1]["text"])
        press(100, f"confirm|{token}")                                   # the NOC's own button still works
        self.assertEqual(rules.acked["rack_02:hot"], "x (via assistant)")
        rules.handle_telegram_update(msg("re-test the AC units", chat=200, user="hvac1"))
        retest = self.sent[-1]["buttons"][0][1].split("|")[1]
        with patch.dict(rules.COMMAND_ROLES, {"retest": {"NOC_LEAD"}}):   # rights are checked again on the press
            press(200, f"confirm|{retest}")
        self.assertIn("Not allowed", self.sent[-1]["text"])

    def test_grounding_unknown_stale_and_missing_data(self):
        self.assertEqual(rules.tool_history("rack_03", "inlet_c"), {"error": "unknown node or field"})
        self.assertEqual(rules.tool_history("rack_02", "ac9_rpm"), {"error": "unknown node or field"})
        with patch.object(rules, "flux_rows", lambda q: []):
            self.assertEqual(rules.tool_history("rack_02", "inlet_c", 30)["data"], "no data")
        status = rules.tool_status()
        self.assertNotIn("rack_03", status["racks"])
        self.assertEqual(status["racks"]["rack_01"], "offline or no fresh data")         # expected rack, no data
        rules.latest["rack_02"]["_t"] = self.now - 120                                   # older than 60 s
        self.assertEqual(rules.tool_status()["racks"]["rack_02"], "offline or no fresh data")

    def test_ai_failure_never_touches_alerts(self):
        agent.PROVIDER, agent.API_KEY, agent.MODEL = "gemini", "k", "m"
        with patch.object(agent, "post_json", side_effect=AssertionError("network on the alert path")):
            rules.alert("power:ac_off", "power", True, "No AC unit is running.")      # must not call the model
        self.assertTrue(self.sent[0]["text"].startswith("CRITICAL"))
        with patch.object(agent, "post_json", side_effect=requests.Timeout()):
            self.sent.clear()
            rules.incident_summary("power:ac_off", "power", "No AC unit is running.")  # model down: plain facts
        self.assertTrue(self.sent and "power now:" in self.sent[0]["text"])
        while not rules.ai_jobs.full():
            rules.ai_jobs.put_nowait(("x", "power", "x"))
        self.sent.clear()
        rules.alert("power:mains", "power", True, "Mains failure (simulated).")       # summary queue full
        self.assertTrue(self.sent[0]["text"].startswith("CRITICAL"))

    def test_provider_errors_are_explained(self):
        self.use("gemini", [])
        for code, words in ((429, "rate limit"), (401, "check AI_API_KEY")):
            response = requests.Response()
            response.status_code = code
            with patch.object(agent, "post_json", side_effect=requests.HTTPError(response=response)):
                rules.handle_telegram_update(msg("status?"))
            self.assertIn(words, self.sent[-1]["text"])


if __name__ == "__main__":
    unittest.main()
