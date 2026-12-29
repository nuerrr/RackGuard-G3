"""Run a read-only Telegram and Gemini demo without the RackGuard backend."""

import json
import os
from pathlib import Path
import sys
import time

from configure_telegram import SetupError, api
from state_paths import telegram_settings_path

RULES = Path(__file__).resolve().parent / "rackguard/backend/rules"
sys.path.insert(0, str(RULES))
import procedures

BANNER = "RackGuard demo | No live hardware"
STATUS = "The Telegram demo is online. There are no live equipment readings in this session."
SYSTEM = """You are RackGuard's read-only assistant for a tabletop data center demo.
RackGuard monitors rack temperature, fans, doors, power and cooling equipment and sends alerts.
No live hardware is connected. Use the team's procedure tool for troubleshooting and preserve
its order, including safety steps. Label hypothetical examples clearly. Never report live
readings or say an action was taken. Keep answers to three short sentences."""


def demo_reply(message, username, group_id, started, ask):
    """Return a reply only for explicitly addressed, read-only commands in the configured group."""
    if str(message.get("chat", {}).get("id")) != group_id or message.get("date", 0) < started:
        return None
    command, _, argument = message.get("text", "").strip().partition(" ")
    verb, _, target = command.casefold().partition("@")
    if target != username.casefold():
        return None
    argument = argument.strip()
    if verb == "/status":
        return STATUS
    if verb == "/steps":
        return procedures.as_text(argument.casefold())
    if verb == "/ask":
        return ask(argument) if argument else f"Send /ask@{username} followed by your question."
    return None


def main():
    settings_path = telegram_settings_path()
    if not settings_path.is_file():
        raise SetupError("Run Configure Telegram Group.cmd first.")
    settings = dict(
        (name, value.strip())
        for name, _, value in (
            line.partition("=") for line in settings_path.read_text(encoding="utf-8-sig").splitlines()
        )
        if name
    )
    token = settings.get("TELEGRAM_TOKEN", "")
    group_id = settings.get("TELEGRAM_CHAT_ID", "")
    if not token or not group_id.startswith("-"):
        raise SetupError("Configure a private Telegram group on this laptop first.")
    if settings.get("AI_PROVIDER") != "gemini" or not settings.get("AI_API_KEY"):
        raise SetupError("Run Configure Gemini Key.cmd to save a Gemini key.")
    for key in ("AI_PROVIDER", "AI_API_KEY", "AI_MODEL"):
        os.environ[key] = settings.get(key, "")
    os.environ["AI_TIMEOUT_S"] = "22"
    import agent

    def ask(question):
        text, _ = agent.ask(
            question,
            ["viewer"],
            {"get_procedure": procedures.find},
            system_prompt=SYSTEM,
            tool_names={"get_procedure"},
        )
        return text

    username = api(token, "getMe")["username"]
    chat = api(token, "getChat", chat_id=group_id)
    if chat.get("type") not in {"group", "supergroup"} or chat.get("username"):
        raise SetupError("Run this demo in a private Telegram group.")
    if api(token, "getWebhookInfo").get("url"):
        raise SetupError("A webhook already uses this bot. Choose a separate demo bot or stop that webhook.")
    started = int(time.time())
    deadline = time.monotonic() + 900
    print(f"Ready in {chat.get('title', 'your private group')}. Ctrl+C stops the demo.")
    print(f"  /status@{username}")
    print(f"  /steps@{username} fan")
    print(f"  /ask@{username} Imagine a rack fan stops. What should the operator check first?")
    print("Questions go to Gemini. The demo ends after 15 minutes or ten replies.")

    offset = 0
    replies = 0
    while time.monotonic() < deadline and replies < 10:
        updates = api(token, "getUpdates", offset=offset, timeout=8, allowed_updates='["message"]')
        for item in updates:
            offset = item["update_id"] + 1
            message = item.get("message", {})
            reply = demo_reply(message, username, group_id, started, ask)
            if reply is None:
                continue
            api(token, "sendMessage", chat_id=group_id, text=f"{BANNER}\n\n{reply[:3500]}",
                reply_parameters=json.dumps({"message_id": message["message_id"]}))
            replies += 1
            print(f"Delivered reply {replies}.", flush=True)
            if replies >= 10 or time.monotonic() >= deadline:
                break
    print("Telegram demo finished.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nTelegram demo stopped.")
    except (SetupError, OSError, KeyError) as error:
        sys.exit(str(error) if isinstance(error, SetupError) else "Could not read the private Telegram settings.")
