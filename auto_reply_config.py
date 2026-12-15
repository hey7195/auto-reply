from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Optional

from loguru import logger


TRAILING_PUNCTUATION = " \t\r\n。！？!?,，、；;：:"
HEADER_PATTERN = re.compile(r"^\[(.+)\]$")


@dataclass(frozen=True)
class AutoReplyRule:
    aliases: tuple[str, ...]
    reply_text: str


class AutoReplyConfig:
    def __init__(self, prompt_dir: str = "prompts"):
        self.prompt_dir = Path(prompt_dir)
        self.welcome_path = self.prompt_dir / "auto_welcome.txt"
        self.rules_path = self.prompt_dir / "auto_reply_rules.txt"
        self._welcome_text = ""
        self._rules: list[AutoReplyRule] = []
        self._file_state: dict[Path, Optional[float]] = {}
        self.reload_if_needed(force=True)

    def reload_if_needed(self, force: bool = False) -> None:
        current_state = self._collect_file_state()
        if not force and current_state == self._file_state:
            return

        try:
            welcome_text = self._load_welcome_text()
            rules = self._load_rules()
        except Exception as exc:
            logger.exception(f"自动回复配置重载失败，保留上一版配置: {exc}")
            return

        self._welcome_text = welcome_text
        self._rules = rules
        self._file_state = current_state
        logger.info("自动回复配置已重载")

    def get_welcome_text(self) -> str:
        return self._welcome_text

    def get_keyword_reply(self, message: str) -> Optional[str]:
        normalized_message = self.normalize_message(message)
        if not normalized_message:
            return None

        exact_matches: list[tuple[int, str]] = []
        substring_matches: list[tuple[int, str]] = []

        for rule in self._rules:
            for alias in rule.aliases:
                if alias == normalized_message:
                    exact_matches.append((len(alias), rule.reply_text))
                elif alias and alias in normalized_message:
                    substring_matches.append((len(alias), rule.reply_text))

        if exact_matches:
            exact_matches.sort(key=lambda item: item[0], reverse=True)
            return exact_matches[0][1]

        if substring_matches:
            substring_matches.sort(key=lambda item: item[0], reverse=True)
            return substring_matches[0][1]

        return None

    def resolve_reply(self, message: str, is_first_contact: bool) -> tuple[Optional[str], Optional[str]]:
        keyword_reply = self.get_keyword_reply(message)
        if keyword_reply:
            return keyword_reply, "keyword"

        if is_first_contact and self._welcome_text:
            return self._welcome_text, "welcome"

        return None, None

    def normalize_message(self, message: str) -> str:
        normalized = (message or "").strip()
        normalized = normalized.rstrip(TRAILING_PUNCTUATION)
        return normalized

    def _collect_file_state(self) -> dict[Path, Optional[float]]:
        return {
            self.welcome_path: self._get_mtime(self.welcome_path),
            self.rules_path: self._get_mtime(self.rules_path),
        }

    def _get_mtime(self, path: Path) -> Optional[float]:
        if not path.exists():
            return None
        return path.stat().st_mtime

    def _load_welcome_text(self) -> str:
        if not self.welcome_path.exists():
            return ""
        return self.welcome_path.read_text(encoding="utf-8").strip()

    def _load_rules(self) -> list[AutoReplyRule]:
        if not self.rules_path.exists():
            return []

        content = self.rules_path.read_text(encoding="utf-8")
        return self._parse_rules(content)

    def _parse_rules(self, content: str) -> list[AutoReplyRule]:
        rules: list[AutoReplyRule] = []
        current_aliases: tuple[str, ...] = ()
        current_body: list[str] = []

        def flush_current_rule() -> None:
            nonlocal current_aliases, current_body
            if not current_aliases:
                current_body = []
                return

            reply_text = "\n".join(current_body).strip()
            if not reply_text:
                logger.warning(f"自动回复规则缺少回复内容，已跳过: {current_aliases}")
            else:
                rules.append(AutoReplyRule(aliases=current_aliases, reply_text=reply_text))
            current_aliases = ()
            current_body = []

        for raw_line in content.splitlines():
            line = raw_line.rstrip("\n")
            header_match = HEADER_PATTERN.match(line.strip())
            if header_match:
                flush_current_rule()
                aliases = tuple(
                    self.normalize_message(alias)
                    for alias in header_match.group(1).split("|")
                    if self.normalize_message(alias)
                )
                if not aliases:
                    logger.warning(f"自动回复规则头部无有效关键词，已跳过: {line}")
                    current_aliases = ()
                    current_body = []
                    continue
                current_aliases = aliases
                current_body = []
                continue

            if not current_aliases:
                if line.strip():
                    logger.warning(f"检测到未归属任何规则头部的文本，已忽略: {line}")
                continue

            current_body.append(raw_line)

        flush_current_rule()
        return rules
