import os
import tempfile
import textwrap
import time
import unittest

from auto_reply_config import AutoReplyConfig


class AutoReplyConfigTests(unittest.TestCase):
    def write_file(self, directory, filename, content):
        path = os.path.join(directory, filename)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def build_config(self, welcome_text="", rules_text=""):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        if welcome_text is not None:
            self.write_file(temp_dir.name, "auto_welcome.txt", welcome_text)
        if rules_text is not None:
            self.write_file(temp_dir.name, "auto_reply_rules.txt", rules_text)
        return AutoReplyConfig(prompt_dir=temp_dir.name)

    def test_exact_keyword_match_returns_configured_reply(self):
        config = self.build_config(
            welcome_text="欢迎",
            rules_text=textwrap.dedent(
                """
                [激活|兑换]
                这是激活说明
                """
            ).strip(),
        )

        self.assertEqual(config.get_keyword_reply("激活"), "这是激活说明")

    def test_longest_substring_match_wins(self):
        config = self.build_config(
            rules_text=textwrap.dedent(
                """
                [续费]
                续费说明

                [续费问题]
                续费问题说明
                """
            ).strip(),
            welcome_text="欢迎",
        )

        self.assertEqual(config.get_keyword_reply("我想看续费问题"), "续费问题说明")

    def test_first_contact_non_keyword_returns_welcome(self):
        config = self.build_config(
            welcome_text="欢迎光临",
            rules_text=textwrap.dedent(
                """
                [激活]
                激活说明
                """
            ).strip(),
        )

        reply_text, reply_type = config.resolve_reply("你好", is_first_contact=True)

        self.assertEqual(reply_text, "欢迎光临")
        self.assertEqual(reply_type, "welcome")

    def test_first_contact_keyword_skips_welcome(self):
        config = self.build_config(
            welcome_text="欢迎光临",
            rules_text=textwrap.dedent(
                """
                [激活]
                激活说明
                """
            ).strip(),
        )

        reply_text, reply_type = config.resolve_reply("激活", is_first_contact=True)

        self.assertEqual(reply_text, "激活说明")
        self.assertEqual(reply_type, "keyword")

    def test_missing_files_fall_back_to_empty_config(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)

        config = AutoReplyConfig(prompt_dir=temp_dir.name)

        self.assertEqual(config.get_welcome_text(), "")
        self.assertIsNone(config.get_keyword_reply("激活"))
        self.assertEqual(config.resolve_reply("你好", is_first_contact=True), (None, None))

    def test_malformed_rule_block_is_ignored(self):
        config = self.build_config(
            welcome_text="欢迎",
            rules_text=textwrap.dedent(
                """
                没有头部的内容

                [激活]
                激活说明
                """
            ).strip(),
        )

        self.assertEqual(config.get_keyword_reply("激活"), "激活说明")
        self.assertIsNone(config.get_keyword_reply("没有头部的内容"))

    def test_reload_if_needed_picks_up_file_changes(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.write_file(temp_dir.name, "auto_welcome.txt", "旧欢迎")
        self.write_file(
            temp_dir.name,
            "auto_reply_rules.txt",
            textwrap.dedent(
                """
                [激活]
                旧规则
                """
            ).strip(),
        )
        config = AutoReplyConfig(prompt_dir=temp_dir.name)

        time.sleep(1.1)
        self.write_file(temp_dir.name, "auto_welcome.txt", "新欢迎")
        rules_path = self.write_file(
            temp_dir.name,
            "auto_reply_rules.txt",
            textwrap.dedent(
                """
                [激活]
                新规则
                """
            ).strip(),
        )
        os.utime(rules_path, None)

        config.reload_if_needed()

        self.assertEqual(config.get_welcome_text(), "新欢迎")
        self.assertEqual(config.get_keyword_reply("激活"), "新规则")


if __name__ == "__main__":
    unittest.main()
