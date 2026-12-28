"""Privately connect one Telegram group to this laptop's RackGuard profile."""
from contextlib import suppress
from getpass import getpass
import json
import os
from pathlib import Path
import re
import secrets
import sys
from tempfile import NamedTemporaryFile
from urllib import error, parse, request
import warnings

from state_paths import telegram_settings_path


class SetupError(Exception):
    pass


def api(token, method, **fields):
    req = request.Request(f"https://api.telegram.org/bot{token}/{method}",
                          data=parse.urlencode(fields).encode("ascii"))
    try:
        with request.urlopen(req, timeout=12) as response:
            result = json.load(response)
    except error.HTTPError as exc:
        if exc.code == 409:
            raise SetupError("Another bot session or webhook is using updates. Stop that session first.") from None
        if exc.code in {401, 404}:
            raise SetupError("Telegram rejected the token. Check the fresh token from BotFather.") from None
        raise SetupError(f"Telegram returned HTTP {exc.code}.") from None
    except (OSError, ValueError):
        raise SetupError("Could not contact Telegram. Check the host's internet connection.") from None
    if not result.get("ok"):
        raise SetupError("Telegram rejected the setup request.")
    return result["result"]


def find_group(updates, command):
    for update in reversed(updates):
        message = update.get("message", {})
        chat = message.get("chat", {})
        if message.get("text", "").strip() != command:
            continue
        if chat.get("type") not in {"group", "supergroup"} or int(chat.get("id", 0)) >= 0:
            continue
        if chat.get("username"):
            raise SetupError("Use a private team group without a public username.")
        return chat
    return None


def save_private_settings(path, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as file:
            temp_path = Path(file.name)
            for key, value in fields.items():
                file.write(f"{key}={value}\n")
        os.replace(temp_path, path)
    finally:
        if temp_path:
            with suppress(FileNotFoundError):
                temp_path.unlink()


def secret(prompt):
    with warnings.catch_warnings():
        # Abort in a non-interactive terminal instead of falling back to echoed input.
        from getpass import GetPassWarning
        warnings.simplefilter("error", GetPassWarning)
        return getpass(prompt).strip()


def main():
    print("Use a private group for the four team members. Add the bot as an ordinary member.")
    print("Stop other RackGuard sessions that use this bot before continuing.")
    token = secret("Paste the fresh BotFather token (hidden): ")
    if not re.fullmatch(r"\d{6,16}:[A-Za-z0-9_-]{25,}", token):
        raise SetupError("That does not look like a full BotFather token.")
    bot = api(token, "getMe")
    username = bot["username"]
    command = f"/status@{username} {secrets.token_hex(4)}"
    print(f"In your private Telegram group, send this one line:\n  {command}")
    group = None
    for _ in range(4):
        input("After sending it, press Enter here to look for the group. ")
        group = find_group(api(token, "getUpdates", timeout=0, limit=100), command)
        if group:
            break
        print("No matching group message yet. Check the bot was added and resend the exact line.")
    if group is None:
        raise SetupError("Group setup was not saved.")
    print(f"Found: {group.get('title', 'private team group').strip()}")
    if input("Type SAVE to use this group, or press Enter to cancel: ").strip().upper() != "SAVE":
        raise SetupError("Group setup was cancelled.")
    fields = {"TELEGRAM_TOKEN": token, "TELEGRAM_CHAT_ID": str(group["id"])}
    ai_key = secret("Optional Gemini API key (hidden). Enter skips AI: ")
    if ai_key:
        fields.update(AI_PROVIDER="gemini", AI_API_KEY=ai_key)
    save_private_settings(telegram_settings_path(), fields)
    print("Saved privately on this Windows account. Start Live USB and press Enter at the Telegram prompt.")


if __name__ == "__main__":
    try:
        main()
    except (SetupError, KeyboardInterrupt, EOFError, OSError, Warning) as exc:
        print(str(exc) if isinstance(exc, SetupError) else "Setup stopped without completing.")
        sys.exit(1)
