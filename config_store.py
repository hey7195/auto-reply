import os
from pathlib import Path

from dotenv import dotenv_values, set_key


def _parse_bool(value, default=False):
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_int(value, default):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


class ConfigStore:
    def __init__(self, env_path=".env", prompt_dir="prompts"):
        self.env_path = Path(env_path)
        self.prompt_dir = Path(prompt_dir)
        self.welcome_path = self.prompt_dir / "auto_welcome.txt"
        self.rules_path = self.prompt_dir / "auto_reply_rules.txt"

    def load(self):
        values = dict(os.environ)
        values.update({key: value for key, value in dotenv_values(self.env_path).items() if value is not None})
        token = str(values.get("CARD_API_TOKEN", "") or "").strip()
        return {
            "autoReplyEnabled": _parse_bool(values.get("AUTO_REPLY_ENABLED"), True),
            "deliveryEnabled": _parse_bool(values.get("ORDER_DELIVERY_ENABLED"), False),
            "toggleKeywords": str(values.get("TOGGLE_KEYWORDS", "。") or "。"),
            "simulateHumanTyping": _parse_bool(values.get("SIMULATE_HUMAN_TYPING"), False),
            "cardApiUrl": str(values.get("CARD_API_URL", "https://api.example.com/cards") or ""),
            "cardApiToken": "",
            "cardApiTokenConfigured": bool(token),
            "cardApiMaxUses": _parse_int(values.get("CARD_API_MAX_USES"), 5),
            "cardApiDurationDays": _parse_int(values.get("CARD_API_DURATION_DAYS"), 1),
            "welcomeText": self._read_text(self.welcome_path),
            "replyRulesText": self._read_text(self.rules_path),
        }

    def save(self, settings):
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.env_path.exists():
            self.env_path.write_text("", encoding="utf-8")
        self.prompt_dir.mkdir(parents=True, exist_ok=True)

        env_updates = {
            "AUTO_REPLY_ENABLED": self._bool_value(settings.get("autoReplyEnabled", True)),
            "ORDER_DELIVERY_ENABLED": self._bool_value(settings.get("deliveryEnabled", False)),
            "TOGGLE_KEYWORDS": str(settings.get("toggleKeywords", "。") or "。"),
            "SIMULATE_HUMAN_TYPING": self._bool_value(settings.get("simulateHumanTyping", False)),
            "CARD_API_URL": str(settings.get("cardApiUrl", "") or ""),
            "CARD_API_MAX_USES": str(_parse_int(settings.get("cardApiMaxUses"), 5)),
            "CARD_API_DURATION_DAYS": str(_parse_int(settings.get("cardApiDurationDays"), 1)),
        }
        token = str(settings.get("cardApiToken", "") or "").strip()
        if token:
            env_updates["CARD_API_TOKEN"] = token

        for key, value in env_updates.items():
            set_key(str(self.env_path), key, value)
            os.environ[key] = value

        if "welcomeText" in settings:
            self.welcome_path.write_text(str(settings.get("welcomeText") or ""), encoding="utf-8")
        if "replyRulesText" in settings:
            self.rules_path.write_text(str(settings.get("replyRulesText") or ""), encoding="utf-8")

        return self.load()

    def get_secret(self, key, default=""):
        values = dict(os.environ)
        values.update({name: value for name, value in dotenv_values(self.env_path).items() if value is not None})
        return str(values.get(key, default) or "")

    def _read_text(self, path):
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def _bool_value(self, value):
        return "True" if _parse_bool(value) else "False"
