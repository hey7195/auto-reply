import unittest
from unittest.mock import patch

from platform_apis import PlatformApis, PlatformTokenError


class FakeResponse:
    def __init__(self, payload, headers=None):
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        return self._payload


class PlatformApisBrowserLoginTests(unittest.TestCase):
    def test_launch_browser_login_and_refresh_cookies_updates_session(self):
        api = PlatformApis()

        with patch(
            "platform_apis.launch_browser_login_and_sync_env",
            return_value="unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc",
        ):
            cookie_str = api.launch_browser_login_and_refresh_cookies()

        self.assertEqual(cookie_str, "unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc")
        self.assertEqual(api.session.cookies.get("unb"), "123")
        self.assertEqual(api.session.cookies.get("cookie2"), "abc")

    def test_get_token_recovers_from_risk_control_via_browser_login(self):
        api = PlatformApis()
        api.session.cookies.set("_m_h5_tk", "oldtoken_suffix", domain=".goofish.com")

        responses = [
            FakeResponse(
                {
                    "ret": [
                        "FAIL_SYS_USER_VALIDATE",
                        "RGV587_ERROR::SM::哎哟喂,被挤爆啦,请稍后重试",
                    ]
                }
            ),
            FakeResponse(
                {
                    "ret": ["SUCCESS::调用成功"],
                    "data": {"accessToken": "fresh-access-token"},
                }
            ),
        ]

        def fake_post(*args, **kwargs):
            return responses.pop(0)

        api.session.post = fake_post

        with patch.object(
            api,
            "launch_browser_login_and_refresh_cookies",
            return_value="unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc",
        ) as browser_login_mock:
            result = api.get_token("device-1")

        browser_login_mock.assert_called_once()
        self.assertEqual(result["data"]["accessToken"], "fresh-access-token")

    def test_get_token_does_not_repeat_browser_login_when_risk_control_persists(self):
        api = PlatformApis()
        api.session.cookies.set("_m_h5_tk", "oldtoken_suffix", domain=".goofish.com")

        def fake_post(*args, **kwargs):
            return FakeResponse(
                {
                    "ret": [
                        "FAIL_SYS_USER_VALIDATE",
                        "RGV587_ERROR::SM::哎哟喂,被挤爆啦,请稍后重试",
                    ]
                }
            )

        api.session.post = fake_post

        with patch.object(
            api,
            "launch_browser_login_and_refresh_cookies",
            return_value="unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc",
        ) as browser_login_mock:
            with self.assertRaises(PlatformTokenError):
                api.get_token("device-1")

        browser_login_mock.assert_called_once()

        with patch.object(api, "launch_browser_login_and_refresh_cookies") as second_browser_login_mock:
            with self.assertRaises(PlatformTokenError):
                api.get_token("device-1")

        second_browser_login_mock.assert_not_called()
