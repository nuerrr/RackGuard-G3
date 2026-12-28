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
        self.assertIn("Rack 2: PROTECTING ITSELF, 27.6 °C", self.sent[-1]["text"])
        self.assertIn("Rack 1: no live readings", self.sent[-1]["text"])

    def test_fan_fault_tells_the_whole_story_without_ai(self):
        """The main demo: what happened, what the system did, how long is left, what to check, who has it."""
        rules.latest["rack_02"].update(inlet_c=25.4, fan_failed=1, backup_failed=0, backup_run=1)
        rules.alert("rack_02:fan", "rack_02", True, "Rack 2 primary fan fault (0 RPM). Backup fan is running.")
        self.assertEqual(rules.ai_jobs.get_nowait()[0], "rack_02:fan")
        self.sent.clear()
        with patch.object(rules, "flux_rows", side_effect=lambda q: [{"_value": 12.0}] if "eta_overheat" in q else []):
            rules.incident_summary("rack_02:fan", "rack_02", "Rack 2 primary fan fault (0 RPM). Backup fan is running.")
        text = self.sent[0]["text"]
        for part in ("25.4 °C", "about 12 min to 27 °C", "backup fan current detected, rotation unverified",
                     "cooling demand set to", "Check first: the main fan", "Nobody has taken it"):
            self.assertIn(part, text)
        self.assertNotIn("{", text)
        rules.latest["rack_02"]["backup_rpm"] = rules.BACKUP_OK_RPM + 100
        self.assertIn("RPM measured", rules.situation("rack_02:fan", "rack_02"))
        del rules.latest["rack_02"]["backup_rpm"]
        rules.acked["rack_02:fan"] = "menna"
        rules.latest["rack_02"].update(backup_run=0)
        story = rules.situation("rack_02:fan", "rack_02")
        self.assertIn("not confirmed running", story)              # a command is never reported as a result
        self.assertIn("In charge: menna.", story)
        rules.alert("rack_02:sensor", "rack_02", True, "Rack 2 sensor fault.")
        self.assertTrue(rules.ai_jobs.empty())                       # a sensor fault stays one short message
        self.assertNotIn("main fan", rules.situation("rack_02:sensor", "rack_02"))

    def test_people_teach_the_bot_what_fixed_it(self):
        rules.alert("rack_02:fan", "rack_02", True, "Rack 2 primary fan fault.")
        self.now += 260
        rules.alert("rack_02:fan", "rack_02", False, "Rack 2 primary fan fault.", resolved_text="Rack 2 primary fan is running again")
        self.assertIn("It took 4 min", self.sent[-1]["text"])
        self.now += 5
        rules.handle_telegram_update(msg("/fixed the power   connector was loose"))
        self.assertIn("Saved for Rack 2 (fan): the power connector was loose", self.sent[-1]["text"])
        past = rules.tool_past_incidents("rack_02:fan")
        self.assertEqual(past["times_in_30_days"], 1)
        self.assertEqual(past["what_people_wrote_that_fixed_it"][0]["note"], "the power connector was loose")
        rules.alert("rack_02:fan", "rack_02", True, "Rack 2 primary fan fault.")          # it happens again
        self.assertIn("the power connector was loose", rules.situation("rack_02:fan", "rack_02"))
        self.assertIn("error", rules.tool_past_incidents('x") |> drop('))

    def test_steps_come_from_the_written_procedures(self):
        kinds = {k for k in rules.routing.TYPES} - {"rack_power", "underutilised", "report"}
        for kind in kinds:                                                                 # every real problem has steps
            self.assertIsNotNone(rules.procedures.find(kind), kind)
        self.assertIn("Switch off the fan's supply before you touch", rules.procedures.as_text("fan"))
        self.assertIn("fan", rules.tool_procedure("magic")["error"])
        rules.handle_telegram_update(msg("/steps mains"))
        self.assertIn("MAINS POWER LOST", self.sent[-1]["text"])
        rules.alert("rack_02:fan", "rack_02", True, "Rack 2 primary fan fault.")
        rules.handle_telegram_update(msg("what should I do?"))                             # no AI key: still useful
        self.assertIn("You do:", self.sent[-1]["text"])

    def test_fix_notes_require_a_recent_resolution_in_the_same_chat(self):
        rules.alert("rack_01:fan", "rack_01", True, "Main fan fault.")
        self.assertIn("no recently resolved alert", rules.save_fix("replaced it", "menna", "100"))
        rules.alert("rack_01:fan", "rack_01", False, "Main fan recovered.")
        rules.alert("rack_02:fan", "rack_02", True, "Main fan fault.")
        self.now += 10
        rules.alert("rack_02:fan", "rack_02", False, "Main fan recovered.")
        self.assertIn("Several alerts resolved", rules.save_fix("replaced it", "menna", "100"))
        self.assertIn("no recent resolution", rules.save_fix("rack_02:fan loose wire", "menna", "300"))
        self.assertIn("no recent resolution", rules.save_fix("rack_02:fan loose wire", "menna", "100", int(self.now) - 1))
        self.assertIn("Saved for Rack 2", rules.save_fix("rack_02:fan loose wire", "menna", "100"))
        self.assertFalse(rules.load_fix_notes("rack_01:fan"))

    def test_follow_up_question_keeps_the_conversation(self):
        self.use("gemini", [{"candidates": [{"content": {"role": "model", "parts": [{"text": t}]}}]} for t in ("Rack 2 is at 27.6 C.", "Rack 1 is offline.")])
        rules.handle_telegram_update(msg("how is rack 2?"))
        rules.handle_telegram_update(msg("and rack 1?"))
        second = self.requests[1][2]["contents"][0]["parts"][0]["text"]
        self.assertIn("how is rack 2?", second)
        self.assertIn("New message: and rack 1?", second)

    def test_group_only_answers_replies_to_its_own_bot_and_allowed_commands(self):
        rules.TG_CHAT = "-100200"
        rules.telegram_bot_id, rules.telegram_bot_name = 42, "rackguardg3teambot"
        seen = []
        def update(text, chat, kind, reply_to=None):
            m = {"text": text, "chat": {"id": chat, "type": kind}, "from": {"id": 7, "username": "u"}}
            if reply_to is not None:
                m["reply_to_message"] = {"from": {"id": reply_to, "is_bot": True}}
            rules.handle_telegram_update({"message": m})
        with patch.object(rules, "answer_question", side_effect=lambda q, chat, roles, by, allow=True: seen.append((q, chat, allow))):
            update("lunch?", -100200, "supergroup")
            update("what is that other bot saying?", -100200, "supergroup", reply_to=99)
            update("what should I do?", -100200, "supergroup", reply_to=42)
            update("/ask@OtherBot can you help?", -100200, "supergroup")
            update("is everything ok?", 7, "private")
            update("how is cooling?", 200, "private")
            update("/rounds@RackGuardG3TeamBot", -100200, "supergroup")
            self.assertIn("Is anything blocking the air inlets?", self.sent[-1]["text"])
            update("/mode low", -100200, "supergroup")
        self.assertEqual(seen, [("what should I do?", "-100200", False), ("how is cooling?", "200", True)])
        self.assertIn("/steps fan", self.sent[-1]["text"])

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
        plain = [m for m in self.sent if m["text"].startswith("WHAT IS HAPPENING")]
        self.assertTrue(plain and all(m["silent"] for m in plain))
        self.assertIn("Now:", plain[0]["text"])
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
        self.assertTrue(self.sent and "Now:" in self.sent[0]["text"])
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
