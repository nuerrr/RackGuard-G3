from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from configure_telegram import SetupError, find_group, save_private_settings


class TelegramGroupSetupTest(unittest.TestCase):
    def test_exact_command_matches_only_the_target_group(self):
        command = "/status@RackGuardG3TeamBot test-challenge"
        group = {"id": -100123456789, "type": "supergroup", "title": "RackGuard Alerts"}
        private = {"id": 100, "type": "private"}
        updates = [{"message": {"chat": group, "text": "/status@RackGuardG3TeamBot other"}},
                   {"message": {"chat": private, "text": command}}]
        self.assertIsNone(find_group(updates, command))
        updates.append({"message": {"chat": group, "text": command}})
        self.assertEqual(find_group(updates, command), group)
        group["username"] = "publicgroup"
        with self.assertRaisesRegex(SetupError, "private team group"):
            find_group(updates, command)

    def test_private_profile_is_written_in_expected_format(self):
        with TemporaryDirectory() as directory:
            file = Path(directory) / "live-profile" / "telegram.env"
            save_private_settings(file, {"TELEGRAM_TOKEN": "test", "TELEGRAM_CHAT_ID": "-123"})
            self.assertEqual(file.read_text(encoding="utf-8"), "TELEGRAM_TOKEN=test\nTELEGRAM_CHAT_ID=-123\n")
            self.assertEqual(list(file.parent.iterdir()), [file])
