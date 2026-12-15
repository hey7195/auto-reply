import asyncio
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import quote
from urllib.request import Request

from browser_cookie_login import (
    build_cookie_string_from_playwright_cookies,
    get_browser_debug_port,
    get_browser_user_data_dir,
    get_missing_required_cookie_keys,
    get_browser_login_cdp_url,
    ensure_browser_login_browser,
    open_url_in_browser_login_browser,
    launch_browser_login_and_sync_env,
    launch_browser_login_and_sync_env_async,
    should_auto_install_playwright_chromium,
    write_cookie_string_to_env,
)


class BrowserCookieLoginTests(unittest.TestCase):
    def test_get_browser_user_data_dir_defaults_to_stable_local_app_profile_path(self):
        with patch.dict("os.environ", {"LOCALAPPDATA": r"C:\Users\hy\AppData\Local"}, clear=False):
            profile_path = get_browser_user_data_dir()

        self.assertEqual(
            profile_path,
            Path(r"C:\Users\hy\AppData\Local\AutoReply\browser_profile\default"),
        )

    def test_get_browser_user_data_dir_resolves_relative_config_from_project_root(self):
        with patch.dict("os.environ", {"BROWSER_LOGIN_USER_DATA_DIR": "data/browser_profile/default"}, clear=False):
            profile_path = get_browser_user_data_dir()

        self.assertEqual(
            profile_path,
            Path(r"E:\python\tools\auto-reply\data\browser_profile\default"),
        )

    def test_get_browser_user_data_dir_uses_stable_default_in_frozen_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            exe_path = Path(temp_dir) / "auto-reply.exe"

            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "executable", str(exe_path)), \
                 patch.dict("os.environ", {"LOCALAPPDATA": r"C:\Users\hy\AppData\Local"}, clear=False):
                profile_path = get_browser_user_data_dir()

        self.assertEqual(
            profile_path,
            Path(r"C:\Users\hy\AppData\Local\AutoReply\browser_profile\default"),
        )

    def test_get_browser_debug_port_defaults_to_fixed_project_port(self):
        self.assertEqual(get_browser_debug_port(), 9222)

    def test_get_browser_login_cdp_url_defaults_to_fixed_local_debug_browser(self):
        self.assertEqual(get_browser_login_cdp_url(), "http://127.0.0.1:9222")

    def test_build_cookie_string_filters_non_goofish_domains(self):
        cookie_str = build_cookie_string_from_playwright_cookies(
            [
                {"name": "unb", "value": "123", "domain": ".goofish.com"},
                {"name": "cookie2", "value": "abc", "domain": ".goofish.com"},
                {"name": "sid", "value": "ignore-me", "domain": ".example.com"},
            ]
        )

        self.assertEqual(cookie_str, "unb=123; cookie2=abc")

    def test_get_missing_required_cookie_keys_reports_absent_values(self):
        missing = get_missing_required_cookie_keys(
            "unb=123; cookie2=abc; cna=xyz; t=token"
        )

        self.assertEqual(missing, ["_m_h5_tk", "_m_h5_tk_enc"])

    def test_write_cookie_string_to_env_updates_existing_cookie_value(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / ".env"
            env_path.write_text("COOKIES_STR=old-cookie\nOTHER=1\n", encoding="utf-8")

            write_cookie_string_to_env("unb=123; cookie2=abc", env_path=env_path)

            self.assertEqual(
                env_path.read_text(encoding="utf-8"),
                'COOKIES_STR=\'unb=123; cookie2=abc\'\nOTHER=1\n',
            )

    def test_should_auto_install_playwright_chromium_matches_missing_executable_error(self):
        self.assertTrue(
            should_auto_install_playwright_chromium(
                RuntimeError("BrowserType.launch: Executable doesn't exist at C:\\missing\\chrome.exe")
            )
        )
        self.assertFalse(
            should_auto_install_playwright_chromium(RuntimeError("some other launch error"))
        )

    def test_ensure_browser_login_browser_starts_fixed_debug_chrome_profile(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile_dir = Path(temp_dir) / "profile"
            with patch.dict(
                "os.environ",
                {
                    "BROWSER_LOGIN_USER_DATA_DIR": str(profile_dir),
                    "BROWSER_LOGIN_DEBUG_PORT": "9333",
                    "BROWSER_LOGIN_BROWSER_PATH": r"C:\Chrome\chrome.exe",
                },
                clear=False,
            ), patch(
                "browser_cookie_login.is_browser_debug_port_open",
                return_value=False,
            ) as port_check, patch(
                "browser_cookie_login.subprocess.Popen",
            ) as popen_mock:
                ensure_browser_login_browser()

        port_check.assert_any_call("127.0.0.1", 9333)
        popen_mock.assert_called_once()
        command = popen_mock.call_args.args[0]
        self.assertEqual(command[0], r"C:\Chrome\chrome.exe")
        self.assertIn("--remote-debugging-port=9333", command)
        self.assertIn(f"--user-data-dir={profile_dir}", command)
        self.assertIn("https://www.goofish.com/im", command)

    def test_ensure_browser_login_browser_hides_child_console_on_windows(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile_dir = Path(temp_dir) / "profile"
            with patch.dict(
                "os.environ",
                {
                    "BROWSER_LOGIN_USER_DATA_DIR": str(profile_dir),
                    "BROWSER_LOGIN_DEBUG_PORT": "9333",
                    "BROWSER_LOGIN_BROWSER_PATH": r"C:\Chrome\chrome.exe",
                },
                clear=False,
            ), patch(
                "browser_cookie_login.is_browser_debug_port_open",
                return_value=False,
            ), patch.object(
                sys,
                "platform",
                "win32",
            ), patch(
                "browser_cookie_login.subprocess.Popen",
            ) as popen_mock:
                ensure_browser_login_browser()

        self.assertEqual(
            subprocess.CREATE_NO_WINDOW,
            popen_mock.call_args.kwargs["creationflags"],
        )

    def test_ensure_browser_login_browser_reuses_running_fixed_debug_browser(self):
        with patch(
            "browser_cookie_login.is_browser_debug_port_open",
            return_value=True,
        ), patch("browser_cookie_login.subprocess.Popen") as popen_mock:
            ensure_browser_login_browser()

        popen_mock.assert_not_called()

    def test_ensure_browser_login_browser_uses_stable_default_profile_dir(self):
        with patch.dict(
            "os.environ",
            {
                "LOCALAPPDATA": r"C:\Users\hy\AppData\Local",
                "BROWSER_LOGIN_DEBUG_PORT": "9333",
                "BROWSER_LOGIN_BROWSER_PATH": r"C:\Chrome\chrome.exe",
            },
            clear=False,
        ), patch(
            "browser_cookie_login.is_browser_debug_port_open",
            return_value=False,
        ), patch(
            "browser_cookie_login.subprocess.Popen",
        ) as popen_mock:
            ensure_browser_login_browser()

        command = popen_mock.call_args.args[0]
        self.assertIn(
            r"--user-data-dir=C:\Users\hy\AppData\Local\AutoReply\browser_profile\default",
            command,
        )

    def test_open_url_in_browser_login_browser_starts_fixed_debug_browser_with_target_url(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            profile_dir = Path(temp_dir) / "profile"
            with patch.dict(
                "os.environ",
                {
                    "BROWSER_LOGIN_USER_DATA_DIR": str(profile_dir),
                    "BROWSER_LOGIN_DEBUG_PORT": "9333",
                    "BROWSER_LOGIN_BROWSER_PATH": r"C:\Chrome\chrome.exe",
                },
                clear=False,
            ), patch(
                "browser_cookie_login.is_browser_debug_port_open",
                return_value=False,
            ), patch(
                "browser_cookie_login.subprocess.Popen",
            ) as popen_mock:
                open_url_in_browser_login_browser("http://127.0.0.1:8765/")

        command = popen_mock.call_args.args[0]
        self.assertIn("--remote-debugging-port=9333", command)
        self.assertIn(f"--user-data-dir={profile_dir}", command)
        self.assertIn("http://127.0.0.1:8765/", command)

    def test_open_url_in_browser_login_browser_opens_new_tab_when_debug_browser_is_running(self):
        panel_url = "http://127.0.0.1:8765/"
        with patch(
            "browser_cookie_login.is_browser_debug_port_open",
            return_value=True,
        ), patch(
            "browser_cookie_login.urlopen"
        ) as urlopen_mock, patch(
            "browser_cookie_login.subprocess.Popen"
        ) as popen_mock:
            open_url_in_browser_login_browser(panel_url)

        popen_mock.assert_not_called()
        request = urlopen_mock.call_args.args[0]
        self.assertIsInstance(request, Request)
        self.assertEqual(request.full_url, f"http://127.0.0.1:9222/json/new?{quote(panel_url, safe='')}")
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(urlopen_mock.call_args.kwargs["timeout"], 3)

    def test_launch_browser_login_sync_wrapper_uses_thread_runner_inside_asyncio_loop(self):
        async def run_case():
            with patch(
                "browser_cookie_login.run_browser_login_async_in_thread",
                return_value="cookie-from-thread",
            ) as runner:
                result = launch_browser_login_and_sync_env(timeout_seconds=5)
            runner.assert_called_once_with(timeout_seconds=5, env_path=None, login_url=None)
            return result

        self.assertEqual(asyncio.run(run_case()), "cookie-from-thread")

    def test_launch_browser_login_uses_running_cdp_browser_without_closing_it(self):
        class FakePage:
            def __init__(self):
                self.urls = []
                self.brought_to_front = False

            async def goto(self, url, **_kwargs):
                self.urls.append(url)

            async def bring_to_front(self):
                self.brought_to_front = True

        class FakeContext:
            def __init__(self):
                self.pages = [FakePage()]

            async def cookies(self):
                return [
                    {"name": "unb", "value": "123", "domain": ".goofish.com"},
                    {"name": "cookie2", "value": "abc", "domain": ".goofish.com"},
                    {"name": "cna", "value": "xyz", "domain": ".goofish.com"},
                    {"name": "t", "value": "token", "domain": ".goofish.com"},
                    {"name": "_m_h5_tk", "value": "tk_1", "domain": ".goofish.com"},
                    {"name": "_m_h5_tk_enc", "value": "enc", "domain": ".goofish.com"},
                ]

        class FakeBrowser:
            def __init__(self):
                self.contexts = [FakeContext()]
                self.closed = False

            async def close(self):
                self.closed = True

        class FakePlaywright:
            class Chromium:
                def __init__(self):
                    self.cdp_url = None
                    self.launch_called = False
                    self.browser = FakeBrowser()

                async def connect_over_cdp(self, cdp_url):
                    self.cdp_url = cdp_url
                    return self.browser

                async def launch_persistent_context(self, *_args, **_kwargs):
                    self.launch_called = True
                    raise AssertionError("launch_persistent_context should not be used in CDP mode")

            def __init__(self):
                self.chromium = self.Chromium()

        class FakeAsyncPlaywrightContext:
            def __init__(self):
                self.playwright = FakePlaywright()

            async def __aenter__(self):
                return self.playwright

            async def __aexit__(self, exc_type, exc, tb):
                return False

        fake_context_manager = FakeAsyncPlaywrightContext()

        with patch(
            "browser_cookie_login.async_playwright",
            return_value=fake_context_manager,
        ), patch(
            "browser_cookie_login.ensure_browser_login_browser",
        ) as ensure_mock, patch(
            "browser_cookie_login.asyncio.sleep",
            new=AsyncMock(),
        ), patch(
            "browser_cookie_login.write_cookie_string_to_env",
        ):
            cookie_str = asyncio.run(launch_browser_login_and_sync_env_async(timeout_seconds=1))

        chromium = fake_context_manager.playwright.chromium
        browser = chromium.browser
        page = browser.contexts[0].pages[0]
        ensure_mock.assert_called_once_with(login_url="https://www.goofish.com/im")
        self.assertEqual(chromium.cdp_url, "http://127.0.0.1:9222")
        self.assertFalse(chromium.launch_called)
        self.assertFalse(browser.closed)
        self.assertEqual(page.urls, ["https://www.goofish.com/im"])
        self.assertTrue(page.brought_to_front)
        self.assertEqual(
            cookie_str,
            "unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc",
        )

    def test_launch_browser_login_retries_after_installing_chromium(self):
        class FakePage:
            def __init__(self):
                self.brought_to_front = False

            async def goto(self, *_args, **_kwargs):
                return None

            async def bring_to_front(self):
                self.brought_to_front = True

        class FakeContext:
            def __init__(self):
                self._cookies = [
                    {"name": "unb", "value": "123", "domain": ".goofish.com"},
                    {"name": "cookie2", "value": "abc", "domain": ".goofish.com"},
                    {"name": "cna", "value": "xyz", "domain": ".goofish.com"},
                    {"name": "t", "value": "token", "domain": ".goofish.com"},
                    {"name": "_m_h5_tk", "value": "tk_1", "domain": ".goofish.com"},
                    {"name": "_m_h5_tk_enc", "value": "enc", "domain": ".goofish.com"},
                ]

            async def new_page(self):
                return FakePage()

            async def cookies(self):
                return self._cookies

        class FakePersistentContext:
            def __init__(self):
                self.closed = False
                self._cookies = [
                    {"name": "unb", "value": "123", "domain": ".goofish.com"},
                    {"name": "cookie2", "value": "abc", "domain": ".goofish.com"},
                    {"name": "cna", "value": "xyz", "domain": ".goofish.com"},
                    {"name": "t", "value": "token", "domain": ".goofish.com"},
                    {"name": "_m_h5_tk", "value": "tk_1", "domain": ".goofish.com"},
                    {"name": "_m_h5_tk_enc", "value": "enc", "domain": ".goofish.com"},
                ]

            @property
            def pages(self):
                return []

            async def new_page(self):
                return FakePage()

            async def cookies(self):
                return self._cookies

            async def close(self):
                self.closed = True

        class FakePlaywrightFirst:
            class Chromium:
                async def launch_persistent_context(self, *_args, **_kwargs):
                    raise RuntimeError(
                        "BrowserType.launch: Executable doesn't exist at C:\\missing\\chrome.exe"
                    )

            def __init__(self):
                self.chromium = self.Chromium()

        class FakePlaywrightSecond:
            class Chromium:
                async def launch_persistent_context(self, user_data_dir, **_kwargs):
                    self.user_data_dir = user_data_dir
                    return FakePersistentContext()

            def __init__(self):
                self.chromium = self.Chromium()

        class FakeAsyncPlaywrightContext:
            def __init__(self, playwright_instance):
                self.playwright_instance = playwright_instance

            async def __aenter__(self):
                return self.playwright_instance

            async def __aexit__(self, exc_type, exc, tb):
                return False

        async_playwright_calls = [
            FakeAsyncPlaywrightContext(FakePlaywrightFirst()),
            FakeAsyncPlaywrightContext(FakePlaywrightSecond()),
        ]
        second_playwright = async_playwright_calls[1].playwright_instance

        def fake_async_playwright():
            return async_playwright_calls.pop(0)

        with patch.dict(
            "os.environ",
            {
                "BROWSER_LOGIN_USE_CDP": "False",
                "LOCALAPPDATA": r"C:\Users\hy\AppData\Local",
            },
            clear=False,
        ), patch(
            "browser_cookie_login.install_playwright_chromium"
        ) as install_mock, patch(
            "browser_cookie_login.write_cookie_string_to_env"
        ) as write_mock, patch(
            "browser_cookie_login.asyncio.sleep",
            new=AsyncMock(),
        ), patch(
            "browser_cookie_login.async_playwright",
            side_effect=fake_async_playwright,
        ):
            cookie_str = asyncio.run(launch_browser_login_and_sync_env_async(timeout_seconds=1))

        install_mock.assert_called_once()
        write_mock.assert_called_once_with(
            "unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc",
            env_path=None,
        )
        self.assertEqual(
            second_playwright.chromium.user_data_dir,
            str(Path(r"C:\Users\hy\AppData\Local\AutoReply\browser_profile\default")),
        )
        self.assertEqual(
            cookie_str,
            "unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc",
        )

    def test_launch_browser_login_waits_before_accepting_existing_profile_cookies(self):
        class FakePage:
            async def goto(self, *_args, **_kwargs):
                return None

            async def bring_to_front(self):
                return None

        class FakePersistentContext:
            @property
            def pages(self):
                return []

            async def new_page(self):
                return FakePage()

            async def cookies(self):
                return [
                    {"name": "unb", "value": "123", "domain": ".goofish.com"},
                    {"name": "cookie2", "value": "abc", "domain": ".goofish.com"},
                    {"name": "cna", "value": "xyz", "domain": ".goofish.com"},
                    {"name": "t", "value": "token", "domain": ".goofish.com"},
                    {"name": "_m_h5_tk", "value": "tk_1", "domain": ".goofish.com"},
                    {"name": "_m_h5_tk_enc", "value": "enc", "domain": ".goofish.com"},
                ]

            async def close(self):
                return None

        class FakePlaywright:
            class Chromium:
                async def launch_persistent_context(self, *_args, **_kwargs):
                    return FakePersistentContext()

            def __init__(self):
                self.chromium = self.Chromium()

        class FakeAsyncPlaywrightContext:
            async def __aenter__(self):
                return FakePlaywright()

            async def __aexit__(self, exc_type, exc, tb):
                return False

        sleep_calls = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        with patch.dict("os.environ", {"BROWSER_LOGIN_USE_CDP": "False"}, clear=False), \
             patch("browser_cookie_login.async_playwright", return_value=FakeAsyncPlaywrightContext()), \
             patch("browser_cookie_login.asyncio.sleep", side_effect=fake_sleep), \
             patch("browser_cookie_login.write_cookie_string_to_env"):
            asyncio.run(launch_browser_login_and_sync_env_async(timeout_seconds=5))

        self.assertIn(3, sleep_calls)
