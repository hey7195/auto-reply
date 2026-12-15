import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import launcher


class LauncherTests(unittest.TestCase):
    def test_ensure_runtime_files_creates_persistent_dirs_and_env(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / ".env.example").write_text("COOKIES_STR=\n", encoding="utf-8")

            launcher.ensure_runtime_files(root)

            self.assertTrue((root / "data" / "browser_profile" / "default").is_dir())
            self.assertTrue((root / "data" / "card_secrets").is_dir())
            self.assertTrue((root / "prompts").is_dir())
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), "COOKIES_STR=\n")

    def test_ensure_runtime_files_copies_bundled_env_example_in_frozen_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bundled_root = root / "_internal"
            bundled_root.mkdir()
            (bundled_root / ".env.example").write_text("COOKIES_STR=\nBROWSER_LOGIN_USE_CDP=True\n", encoding="utf-8")

            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "_MEIPASS", str(bundled_root), create=True):
                launcher.ensure_runtime_files(root)

            self.assertEqual(
                (root / ".env").read_text(encoding="utf-8"),
                "COOKIES_STR=\nBROWSER_LOGIN_USE_CDP=True\n",
            )

    def test_ensure_runtime_files_restores_empty_env_from_bundled_example(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bundled_root = root / "_internal"
            bundled_root.mkdir()
            (root / ".env").write_text("", encoding="utf-8")
            (bundled_root / ".env.example").write_text("COOKIES_STR=\n", encoding="utf-8")

            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "_MEIPASS", str(bundled_root), create=True):
                launcher.ensure_runtime_files(root)

            self.assertEqual((root / ".env").read_text(encoding="utf-8"), "COOKIES_STR=\n")

    def test_ensure_runtime_files_keeps_existing_env(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bundled_root = root / "_internal"
            bundled_root.mkdir()
            (root / ".env").write_text("COOKIES_STR=existing\n", encoding="utf-8")
            (bundled_root / ".env.example").write_text("COOKIES_STR=\n", encoding="utf-8")

            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "_MEIPASS", str(bundled_root), create=True):
                launcher.ensure_runtime_files(root)

            self.assertEqual((root / ".env").read_text(encoding="utf-8"), "COOKIES_STR=existing\n")

    def test_ensure_runtime_files_copies_bundled_prompt_defaults(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bundled_prompt_dir = root / "_internal" / "prompts"
            bundled_prompt_dir.mkdir(parents=True)
            (bundled_prompt_dir / "auto_welcome.txt").write_text("欢迎模板", encoding="utf-8")
            (bundled_prompt_dir / "auto_reply_rules.txt").write_text("规则模板", encoding="utf-8")
            (bundled_prompt_dir / "delivery_flow.txt").write_text("发货流程", encoding="utf-8")

            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "_MEIPASS", str(root / "_internal"), create=True):
                launcher.ensure_runtime_files(root)

            self.assertEqual((root / "prompts" / "auto_welcome.txt").read_text(encoding="utf-8"), "欢迎模板")
            self.assertEqual((root / "prompts" / "auto_reply_rules.txt").read_text(encoding="utf-8"), "规则模板")
            self.assertEqual((root / "prompts" / "delivery_flow.txt").read_text(encoding="utf-8"), "发货流程")

    def test_ensure_runtime_files_restores_empty_prompt_files_from_bundled_defaults(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            prompt_dir = root / "prompts"
            bundled_prompt_dir = root / "_internal" / "prompts"
            prompt_dir.mkdir()
            bundled_prompt_dir.mkdir(parents=True)
            (prompt_dir / "auto_welcome.txt").write_text("", encoding="utf-8")
            (bundled_prompt_dir / "auto_welcome.txt").write_text("欢迎模板", encoding="utf-8")

            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "_MEIPASS", str(root / "_internal"), create=True):
                launcher.ensure_runtime_files(root)

            self.assertEqual((prompt_dir / "auto_welcome.txt").read_text(encoding="utf-8"), "欢迎模板")

    def test_ensure_runtime_files_keeps_existing_prompt_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            prompt_dir = root / "prompts"
            bundled_prompt_dir = root / "_internal" / "prompts"
            prompt_dir.mkdir()
            bundled_prompt_dir.mkdir(parents=True)
            (prompt_dir / "auto_welcome.txt").write_text("用户欢迎语", encoding="utf-8")
            (bundled_prompt_dir / "auto_welcome.txt").write_text("默认欢迎语", encoding="utf-8")

            launcher.ensure_runtime_files(root)

            self.assertEqual((prompt_dir / "auto_welcome.txt").read_text(encoding="utf-8"), "用户欢迎语")

    def test_load_environment_defaults_to_persistent_debug_browser(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / ".env").write_text("", encoding="utf-8")

            with patch.dict("os.environ", {}, clear=True):
                launcher.load_environment(root)
                self.assertEqual("True", __import__("os").environ["OPEN_PANEL_ON_STARTUP"])
                self.assertEqual("True", __import__("os").environ["ENABLE_BROWSER_LOGIN_ON_STARTUP"])
                self.assertEqual("True", __import__("os").environ["BROWSER_LOGIN_USE_CDP"])
                self.assertNotIn("BROWSER_LOGIN_USER_DATA_DIR", __import__("os").environ)

    def test_configure_windowed_stdio_redirects_missing_streams_to_launcher_log(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "stdout", None), \
                 patch.object(sys, "stderr", None):
                log_path = launcher.configure_windowed_stdio(root)
                print("windowed startup log")
                sys.stdout.flush()
                redirected_stream = sys.stdout

                self.assertEqual(log_path, root / "data" / "launcher.log")
                self.assertIn("windowed startup log", log_path.read_text(encoding="utf-8"))
                redirected_stream.close()

    def test_create_panel_server_uses_configured_host_and_port(self):
        server = launcher.create_panel_server(launcher.app, "127.0.0.1", 9876)

        self.assertEqual(server.config.host, "127.0.0.1")
        self.assertEqual(server.config.port, 9876)
        self.assertEqual(server.config.log_level, "info")

    def test_panel_service_can_start_stop_and_start_again(self):
        class FakeServer:
            def __init__(self):
                self.should_exit = False
                self.run_calls = 0

            def run(self):
                self.run_calls += 1

        created_servers = []

        def server_factory(_app, host, port):
            self.assertEqual(_app, launcher.app)
            self.assertEqual(host, "127.0.0.1")
            self.assertEqual(port, 8765)
            server = FakeServer()
            created_servers.append(server)
            return server

        service = launcher.PanelService(launcher.app, "127.0.0.1", 8765, server_factory=server_factory)

        service.start()
        service.stop()
        service.start()
        service.stop()

        self.assertEqual(len(created_servers), 2)
        self.assertTrue(all(server.should_exit for server in created_servers))
        self.assertTrue(all(server.run_calls == 1 for server in created_servers))

    def test_main_opens_platform_in_persistent_debug_browser_before_serving_panel(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / ".env").write_text("", encoding="utf-8")

            with patch("launcher.app_root", return_value=root), \
                 patch("launcher.os.chdir") as chdir_mock, \
                 patch("launcher.ensure_runtime_files") as ensure_files_mock, \
                 patch("launcher.ensure_browser_login_browser") as ensure_browser_mock, \
                 patch("launcher.run_control_window") as control_window_mock, \
                 patch("launcher.print") as print_mock, \
                 patch.dict("os.environ", {"LOCALAPPDATA": str(root / "localappdata")}, clear=True):
                launcher.main()

                chdir_mock.assert_called_once_with(root)
                ensure_files_mock.assert_called_once_with(root)
                ensure_browser_mock.assert_called_once_with(login_url="https://www.goofish.com/im")
                self.assertIn("Platform browser profile:", print_mock.call_args.args[0])
                control_window_mock.assert_called_once_with(
                    launcher.app,
                    "127.0.0.1",
                    8765,
                    "http://127.0.0.1:8765/",
                    launcher.get_browser_user_data_dir(),
                )
                self.assertEqual("True", __import__("os").environ["OPEN_PANEL_ON_STARTUP"])

    def test_launcher_does_not_use_system_default_browser(self):
        source = Path(launcher.__file__).read_text(encoding="utf-8")

        self.assertNotIn("webbrowser", source)

    def test_pyinstaller_spec_includes_playwright_driver_data(self):
        spec = (Path(launcher.__file__).resolve().parent / "auto-reply.spec").read_text(encoding="utf-8")

        self.assertIn('collect_data_files("playwright")', spec)
        self.assertIn("playwright_datas", spec)

    def test_pyinstaller_spec_builds_windowed_exe_without_console(self):
        spec = (Path(launcher.__file__).resolve().parent / "auto-reply.spec").read_text(encoding="utf-8")

        self.assertIn("console=False", spec)
        self.assertNotIn("console=True", spec)


if __name__ == "__main__":
    unittest.main()
