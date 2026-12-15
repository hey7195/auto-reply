import os
import tempfile
import unittest

from config_store import ConfigStore


class ConfigStoreTests(unittest.TestCase):
    def test_load_returns_defaults_from_env_and_prompt_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = os.path.join(temp_dir, ".env")
            prompt_dir = os.path.join(temp_dir, "prompts")
            os.makedirs(prompt_dir)
            with open(env_path, "w", encoding="utf-8") as file:
                file.write(
                    "ORDER_DELIVERY_ENABLED=True\n"
                    "CARD_API_URL=https://api.example.com/cards\n"
                    "CARD_API_TOKEN=secret-token\n"
                    "CARD_API_MAX_USES=5\n"
                    "CARD_API_DURATION_DAYS=1\n"
                )
            with open(os.path.join(prompt_dir, "auto_welcome.txt"), "w", encoding="utf-8") as file:
                file.write("welcome text")
            with open(os.path.join(prompt_dir, "auto_reply_rules.txt"), "w", encoding="utf-8") as file:
                file.write("[hello]\nreply")

            store = ConfigStore(env_path=env_path, prompt_dir=prompt_dir)

            settings = store.load()

            self.assertTrue(settings["deliveryEnabled"])
            self.assertNotIn("deliveryRedeemLink", settings)
            self.assertEqual(settings["cardApiUrl"], "https://api.example.com/cards")
            self.assertEqual(settings["cardApiToken"], "")
            self.assertTrue(settings["cardApiTokenConfigured"])
            self.assertEqual(settings["cardApiMaxUses"], 5)
            self.assertEqual(settings["cardApiDurationDays"], 1)
            self.assertEqual(settings["welcomeText"], "welcome text")
            self.assertEqual(settings["replyRulesText"], "[hello]\nreply")

    def test_save_updates_env_and_prompt_files_without_echoing_secret(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = os.path.join(temp_dir, ".env")
            prompt_dir = os.path.join(temp_dir, "prompts")
            os.makedirs(prompt_dir)
            with open(env_path, "w", encoding="utf-8") as file:
                file.write("CARD_API_TOKEN=old-token\n")

            store = ConfigStore(env_path=env_path, prompt_dir=prompt_dir)

            settings = store.save(
                {
                    "autoReplyEnabled": False,
                    "deliveryEnabled": True,
                    "cardApiUrl": "https://api.example.com/cards",
                    "cardApiToken": "new-token",
                    "cardApiMaxUses": 8,
                    "cardApiDurationDays": 3,
                    "welcomeText": "new welcome",
                    "replyRulesText": "[a]\nb",
                }
            )

            self.assertFalse(settings["autoReplyEnabled"])
            self.assertEqual(settings["cardApiToken"], "")
            self.assertTrue(settings["cardApiTokenConfigured"])
            with open(env_path, "r", encoding="utf-8") as file:
                env_content = file.read()
            self.assertIn("CARD_API_TOKEN='new-token'", env_content)
            self.assertIn("CARD_API_MAX_USES='8'", env_content)
            with open(os.path.join(prompt_dir, "auto_welcome.txt"), "r", encoding="utf-8") as file:
                self.assertEqual(file.read(), "new welcome")
            with open(os.path.join(prompt_dir, "auto_reply_rules.txt"), "r", encoding="utf-8") as file:
                self.assertEqual(file.read(), "[a]\nb")


if __name__ == "__main__":
    unittest.main()
