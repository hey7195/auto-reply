import unittest
import base64
import json
import asyncio
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from loguru import logger

from auto_reply_config import AutoReplyConfig
from card_api_client import CardApiOutOfStockError
from card_secret_store import CardSecretOutOfStockError
from main import AutoReplyLive, prepare_startup_cookie_string


class FakeContextManager:
    def __init__(self, has_messages):
        self.has_messages = has_messages
        self.messages = []
        self.delivery_attempts = {}

    def has_messages_by_chat(self, chat_id):
        return self.has_messages

    def add_message_by_chat(self, chat_id, user_id, item_id, role, content, display_name=None):
        self.messages.append(
            {
                "chat_id": chat_id,
                "user_id": user_id,
                "item_id": item_id,
                "role": role,
                "content": content,
                "display_name": display_name,
            }
        )

    def get_delivery_attempt(self, order_id):
        return self.delivery_attempts.get(order_id)

    def upsert_delivery_attempt(self, order_id, **fields):
        existing = dict(self.delivery_attempts.get(order_id, {"order_id": order_id}))
        existing.update({key: value for key, value in fields.items() if value is not None})
        self.delivery_attempts[order_id] = existing


class FakeCardSecretStore:
    def __init__(self, secrets=None, error=None):
        self.secrets = list(secrets or [])
        self.error = error
        self.calls = []

    def reserve_next_secret(self, item_id):
        self.calls.append(item_id)
        if self.error:
            raise self.error
        if not self.secrets:
            raise RuntimeError("no secrets")
        return self.secrets.pop(0)

    def get_item_file_path(self, item_id):
        return f"data/card_secrets/{item_id}.txt"


class FakeDeliveryMailer:
    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def send_admin_alert(self, subject, text):
        self.calls.append((subject, text))
        return self.result


class FakePlatformApis:
    def __init__(self, order_detail):
        self.order_detail = order_detail
        self.calls = []

    def query_order_detail_for_delivery(self, order_id):
        self.calls.append(order_id)
        return self.order_detail


class FakeCardApiClient:
    def __init__(self, result=None, inventory=None, error=None):
        self.result = result
        self.inventory = inventory
        self.error = error
        self.calls = []
        self.inventory_calls = 0

    def generate_card(self, order_id):
        self.calls.append(order_id)
        if self.error:
            raise self.error
        return self.result

    def get_inventory(self):
        self.inventory_calls += 1
        return {"available": self.inventory}


class FakeWebSocket:
    def __init__(self):
        self.messages = []
        self.closed = False

    async def send(self, payload):
        self.messages.append(payload)


class ClosingFakeWebSocket(FakeWebSocket):
    def __init__(self):
        super().__init__()
        self.closed = True

    async def send(self, payload):
        raise RuntimeError("sent 1000 (OK); then received 1000 (OK)")


EXPECTED_LOCAL_DELIVERY_MESSAGE = (
    "🚀 发货成功，请查收：\n\n"
    "卡密链接：\ncode-1"
)


def disable_delivery_flow(live):
    live.delivery_flow_config = None
    live.delivery_flow_config_path = None


class InitValidationTests(unittest.TestCase):
    def test_init_raises_clear_error_when_unb_cookie_is_missing(self):
        fake_platform = MagicMock()
        fake_platform.session.cookies.update = MagicMock()

        with patch("main.PlatformApis", return_value=fake_platform):
            with self.assertRaisesRegex(ValueError, "COOKIES_STR.*unb"):
                AutoReplyLive(
                    "_samesite_flag_=true; cookie2=abc123; t=token123; XSRF-TOKEN=token456"
                )

    def test_init_defaults_proactive_token_refresh_to_enabled(self):
        fake_platform = MagicMock()
        fake_platform.session.cookies.update = MagicMock()

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENABLE_PROACTIVE_TOKEN_REFRESH", None)
            with patch("main.PlatformApis", return_value=fake_platform), \
                 patch("main.ChatContextManager", return_value=MagicMock()), \
                 patch("main.AutoReplyConfig", return_value=MagicMock()), \
                 patch("main.CardSecretStore", return_value=MagicMock()), \
                 patch("main.DeliveryMailer.from_env", return_value=MagicMock()):
                live = AutoReplyLive("unb=2983562146; cookie2=abc123")

        self.assertTrue(live.enable_proactive_token_refresh)

    def test_prepare_startup_cookie_string_uses_browser_login_by_default(self):
        with patch.dict(os.environ, {"COOKIES_STR": "stale-cookie"}, clear=False):
            os.environ.pop("ENABLE_BROWSER_LOGIN_ON_STARTUP", None)
            with patch("main.ensure_browser_login_browser") as ensure_browser_mock, \
                 patch(
                "main.launch_browser_login_and_sync_env",
                return_value="fresh-cookie",
            ) as browser_login_mock:
                cookie_str = prepare_startup_cookie_string()

        ensure_browser_mock.assert_called_once()
        browser_login_mock.assert_called_once()
        self.assertEqual(cookie_str, "fresh-cookie")

    def test_prepare_startup_cookie_string_reuses_complete_cookie_without_browser_login(self):
        complete_cookie = "unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc"
        with patch.dict(os.environ, {"COOKIES_STR": complete_cookie}, clear=False):
            os.environ.pop("ENABLE_BROWSER_LOGIN_ON_STARTUP", None)
            with patch("main.ensure_browser_login_browser") as ensure_browser_mock, \
                 patch("main.launch_browser_login_and_sync_env") as browser_login_mock:
                cookie_str = prepare_startup_cookie_string()

        ensure_browser_mock.assert_not_called()
        browser_login_mock.assert_not_called()
        self.assertEqual(cookie_str, complete_cookie)

    def test_prepare_startup_cookie_string_can_disable_startup_browser(self):
        complete_cookie = "unb=123; cookie2=abc; cna=xyz; t=token; _m_h5_tk=tk_1; _m_h5_tk_enc=enc"
        with patch.dict(
            os.environ,
            {
                "COOKIES_STR": complete_cookie,
                "ENABLE_BROWSER_LOGIN_ON_STARTUP": "True",
                "OPEN_BROWSER_LOGIN_ON_STARTUP": "False",
            },
            clear=False,
        ):
            with patch("main.ensure_browser_login_browser") as ensure_browser_mock, \
                 patch("main.launch_browser_login_and_sync_env") as browser_login_mock:
                cookie_str = prepare_startup_cookie_string()

        ensure_browser_mock.assert_not_called()
        browser_login_mock.assert_not_called()
        self.assertEqual(cookie_str, complete_cookie)

    def test_prepare_startup_cookie_string_skips_browser_login_when_disabled(self):
        with patch.dict(
            os.environ,
            {
                "COOKIES_STR": "existing-cookie",
                "ENABLE_BROWSER_LOGIN_ON_STARTUP": "False",
            },
            clear=False,
        ):
            with patch("main.ensure_browser_login_browser") as ensure_browser_mock, \
                 patch("main.launch_browser_login_and_sync_env") as browser_login_mock:
                cookie_str = prepare_startup_cookie_string()

        ensure_browser_mock.assert_not_called()
        browser_login_mock.assert_not_called()
        self.assertEqual(cookie_str, "existing-cookie")


class RuleOnlyRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_init_refreshes_token_even_when_current_token_exists(self):
        live = object.__new__(AutoReplyLive)
        live.current_token = "stale-token"
        live.last_token_refresh_time = time.time()
        live.token_refresh_interval = 3600
        live.device_id = "device-1"

        async def fake_refresh_token():
            live.current_token = "fresh-token"
            return "fresh-token"

        live.refresh_token = fake_refresh_token
        websocket = FakeWebSocket()

        with patch("main.asyncio.sleep", new=AsyncMock()):
            await live.init(websocket)

        self.assertEqual(len(websocket.messages), 2)
        register_payload = json.loads(websocket.messages[0])
        self.assertEqual(register_payload["headers"]["token"], "fresh-token")

    async def test_start_background_tasks_skips_token_refresh_loop_when_disabled(self):
        live = object.__new__(AutoReplyLive)
        live.enable_proactive_token_refresh = False
        live.heartbeat_task = None
        live.token_refresh_task = None
        live.heartbeat_loop = AsyncMock()
        live.token_refresh_loop = AsyncMock()
        created = []

        def fake_create_task(coro):
            created.append(coro)
            coro.close()
            return MagicMock()

        with patch("main.asyncio.create_task", side_effect=fake_create_task):
            live.start_background_tasks(websocket=None)

        live.heartbeat_loop.assert_called_once_with(None)
        live.token_refresh_loop.assert_not_called()
        self.assertEqual(len(created), 1)
        self.assertIsNone(live.token_refresh_task)

    async def test_unmatched_non_first_contact_returns_no_reply(self):
        live = object.__new__(AutoReplyLive)
        live.auto_reply_config = AutoReplyConfig(prompt_dir="prompts")
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply

        handled = await live.handle_rule_only_reply(
            websocket=None,
            chat_id="chat-1",
            send_user_id="buyer-1",
            item_id="item-1",
            send_message="杩欎釜杩樻湁鍒殑闂",
            send_user_name="Alice",
        )

        self.assertTrue(handled)
        self.assertEqual(live.sent_replies, [])
        self.assertEqual(len(live.context_manager.messages), 1)
        self.assertEqual(live.context_manager.messages[0]["role"], "user")
        self.assertEqual(live.context_manager.messages[0]["display_name"], "Alice")

    async def test_auto_reply_disabled_records_user_message_without_reply(self):
        live = object.__new__(AutoReplyLive)
        live.auto_reply_config = AutoReplyConfig(prompt_dir="prompts")
        live.context_manager = FakeContextManager(has_messages=False)
        live.auto_reply_enabled = False
        live.myid = "seller-1"
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply

        handled = await live.handle_rule_only_reply(
            websocket=None,
            chat_id="chat-1",
            send_user_id="buyer-1",
            item_id="item-1",
            send_message="激活",
            send_user_name="Alice",
        )

        self.assertTrue(handled)
        self.assertEqual(live.sent_replies, [])
        self.assertEqual(len(live.context_manager.messages), 1)
        self.assertEqual(live.context_manager.messages[0]["role"], "user")
        self.assertEqual(live.context_manager.messages[0]["display_name"], "Alice")

    async def test_first_contact_welcome_checks_inventory_and_mentions_empty_stock(self):
        live = object.__new__(AutoReplyLive)
        live.auto_reply_config = AutoReplyConfig(prompt_dir="prompts")
        live.auto_reply_config.resolve_reply = lambda _message, _is_first_contact: ("欢迎咨询", "welcome")
        live.context_manager = FakeContextManager(has_messages=False)
        live.auto_reply_enabled = True
        live.myid = "seller-1"
        live.card_api_client = FakeCardApiClient(inventory=0)
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply

        handled = await live.handle_rule_only_reply(
            websocket=None,
            chat_id="chat-1",
            send_user_id="buyer-1",
            item_id="item-1",
            send_message="你好",
            send_user_name="Alice",
        )

        self.assertTrue(handled)
        self.assertEqual(live.card_api_client.inventory_calls, 1)
        self.assertEqual(
            live.sent_replies,
            [("chat-1", "buyer-1", "欢迎咨询\n\n如果需要请稍后再拍。")],
        )

    async def test_non_first_contact_does_not_check_inventory_for_keyword_reply(self):
        live = object.__new__(AutoReplyLive)
        live.auto_reply_config = AutoReplyConfig(prompt_dir="prompts")
        live.auto_reply_config.resolve_reply = lambda _message, _is_first_contact: ("关键词回复", "keyword")
        live.context_manager = FakeContextManager(has_messages=True)
        live.auto_reply_enabled = True
        live.myid = "seller-1"
        live.card_api_client = FakeCardApiClient(inventory=0)
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply

        handled = await live.handle_rule_only_reply(
            websocket=None,
            chat_id="chat-1",
            send_user_id="buyer-1",
            item_id="item-1",
            send_message="激活",
            send_user_name="Alice",
        )

        self.assertTrue(handled)
        self.assertEqual(live.card_api_client.inventory_calls, 0)
        self.assertEqual(live.sent_replies, [("chat-1", "buyer-1", "关键词回复")])

    async def test_send_text_reply_uses_current_websocket_when_fallback_is_closed(self):
        live = object.__new__(AutoReplyLive)
        live.myid = "seller-1"
        live.simulate_human_typing = False
        live.ws = FakeWebSocket()
        old_websocket = ClosingFakeWebSocket()

        await live.send_text_reply(old_websocket, "59337851250", "2217743439103", "hello")

        self.assertEqual(old_websocket.messages, [])
        self.assertEqual(len(live.ws.messages), 1)
        payload = json.loads(live.ws.messages[0])
        self.assertEqual(payload["body"][0]["cid"], "59337851250@goofish")

    async def test_pending_shipment_order_sends_item_card_secret_and_link(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-1"])
        live.delivery_mailer = FakeDeliveryMailer()
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
                "buyerNickname": "buyer-name",
                "itemTitle": "product-title",
                "actualPaid": 15,
                "orderTime": "2026-03-15 17:20:00",
            }
        )
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        handled = await live.handle_delivery_order_event(
            websocket=None,
            order_id="4502119251258018232",
            chat_id="59337851250",
            buyer_user_id="2217743439103",
            item_id="1031102986958",
        )

        self.assertTrue(handled)
        self.assertEqual(
            live.sent_replies,
            [("59337851250", "2217743439103", EXPECTED_LOCAL_DELIVERY_MESSAGE)],
        )
        self.assertEqual(
            live.context_manager.delivery_attempts["4502119251258018232"]["status"],
            "completed",
        )
        self.assertEqual(
            live.context_manager.delivery_attempts["4502119251258018232"]["assigned_secret"],
            "code-1",
        )
        self.assertNotIn("兑换链接", live.sent_replies[0][2])
        self.assertNotIn("兑换码 + 邮箱", live.sent_replies[0][2])

    async def test_pending_shipment_order_sends_configured_statement_and_consent_notice_before_card(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-1"])
        live.delivery_mailer = FakeDeliveryMailer()
        disable_delivery_flow(live)
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
                "paymentTime": "2026-03-15 17:20:00",
            }
        )
        live.sent_replies = []

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "delivery_flow.txt"
            config_path.write_text(
                "\n".join(
                    [
                        "[发货声明]",
                        "声明内容",
                        "",
                        "[默认同意提示]",
                        "如果您不同意，请在 {退款截止时间} 前申请退款。",
                        "否则将默认您同意声明，并自动为您发货！",
                        "",
                        "[卡密发送延迟秒数]",
                        "30",
                        "",
                        "[登录教程]",
                        "教程内容",
                    ]
                ),
                encoding="utf-8",
            )
            live.delivery_flow_config_path = str(config_path)

            async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
                live.sent_replies.append((chat_id, send_user_id, reply_text))

            live.send_text_reply = fake_send_text_reply
            live.clear_delivery_poll_retry_state = lambda chat_id: None
            live.ws = FakeWebSocket()

            original_sleep = asyncio.sleep
            with patch("main.asyncio.sleep", new=AsyncMock()) as sleep_mock:
                handled = await live.handle_delivery_order_event(
                    websocket=None,
                    order_id="4502119251258018232",
                    chat_id="59337851250",
                    buyer_user_id="2217743439103",
                    item_id="1031102986958",
                )
                delivery_task = next(iter(live.delivery_completion_tasks.values()))
                self.assertEqual(
                    live.sent_replies,
                    [
                        ("59337851250", "2217743439103", "声明内容"),
                        (
                            "59337851250",
                            "2217743439103",
                            "如果您不同意，请在 2026-03-15 17:25 前申请退款。\n否则将默认您同意声明，并自动为您发货！",
                        ),
                    ],
                )
                await delivery_task
                await original_sleep(0)

        self.assertTrue(handled)
        self.assertEqual(
            live.sent_replies,
            [
                ("59337851250", "2217743439103", "声明内容"),
                (
                    "59337851250",
                    "2217743439103",
                    "如果您不同意，请在 2026-03-15 17:25 前申请退款。\n否则将默认您同意声明，并自动为您发货！",
                ),
                ("59337851250", "2217743439103", EXPECTED_LOCAL_DELIVERY_MESSAGE),
                ("59337851250", "2217743439103", "教程内容"),
            ],
        )
        sleep_mock.assert_awaited_once_with(30)

    async def test_delivery_flow_records_sent_messages_for_panel_history(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-1"])
        live.delivery_mailer = FakeDeliveryMailer()
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
                "paymentTime": "2026-03-15 17:20:00",
            }
        )
        live.sent_replies = []

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "delivery_flow.txt"
            config_path.write_text(
                "\n".join(
                    [
                        "[发货声明]",
                        "声明内容",
                        "",
                        "[默认同意提示]",
                        "同意提示",
                        "",
                        "[卡密发送延迟秒数]",
                        "0",
                        "",
                        "[登录教程]",
                        "教程内容",
                    ]
                ),
                encoding="utf-8",
            )
            live.delivery_flow_config_path = str(config_path)

            async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
                live.sent_replies.append((chat_id, send_user_id, reply_text))

            live.send_text_reply = fake_send_text_reply
            live.clear_delivery_poll_retry_state = lambda chat_id: None

            handled = await live.handle_delivery_order_event(
                websocket=None,
                order_id="4502119251258018232",
                chat_id="59337851250",
                buyer_user_id="2217743439103",
                item_id="1031102986958",
            )

        self.assertTrue(handled)
        self.assertEqual(
            [message["content"] for message in live.context_manager.messages],
            ["声明内容", "同意提示", EXPECTED_LOCAL_DELIVERY_MESSAGE, "教程内容"],
        )
        self.assertTrue(
            all(message["role"] == "assistant" for message in live.context_manager.messages)
        )

    async def test_delivery_delay_schedules_card_send_without_blocking_order_handler(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-1"])
        live.delivery_mailer = FakeDeliveryMailer()
        disable_delivery_flow(live)
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
                "paymentTime": "2026-03-15 17:20:00",
            }
        )
        live.sent_replies = []

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "delivery_flow.txt"
            config_path.write_text(
                "\n".join(
                    [
                        "[发货声明]",
                        "声明内容",
                        "",
                        "[默认同意提示]",
                        "同意提示",
                        "",
                        "[卡密发送延迟秒数]",
                        "30",
                        "",
                        "[登录教程]",
                        "教程内容",
                    ]
                ),
                encoding="utf-8",
            )
            live.delivery_flow_config_path = str(config_path)

            async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
                live.sent_replies.append((websocket, chat_id, send_user_id, reply_text))

            live.send_text_reply = fake_send_text_reply
            live.clear_delivery_poll_retry_state = lambda chat_id: None
            created_tasks = []
            original_create_task = asyncio.create_task
            original_sleep = asyncio.sleep
            sleep_calls = []
            release_sleep = asyncio.Event()

            def fake_create_task(coro):
                task = original_create_task(coro)
                created_tasks.append(task)
                return task

            async def controlled_sleep(delay):
                sleep_calls.append(delay)
                await release_sleep.wait()

            old_websocket = ClosingFakeWebSocket()
            live.ws = FakeWebSocket()

            with patch("main.asyncio.create_task", side_effect=fake_create_task), \
                 patch("main.asyncio.sleep", side_effect=controlled_sleep):
                handled = await live.handle_delivery_order_event(
                    websocket=old_websocket,
                    order_id="4502119251258018232",
                    chat_id="59337851250",
                    buyer_user_id="2217743439103",
                    item_id="1031102986958",
                )
                await original_sleep(0)

            self.assertTrue(handled)
            self.assertEqual(
                [call[3] for call in live.sent_replies],
                ["声明内容", "同意提示"],
            )
            self.assertEqual(len(created_tasks), 1)
            self.assertEqual(
                live.context_manager.delivery_attempts["4502119251258018232"]["status"],
                "reserved",
            )
            self.assertEqual(sleep_calls, [30])

            release_sleep.set()
            await created_tasks[0]
            await original_sleep(0)

        self.assertEqual(
            [call[3] for call in live.sent_replies],
            ["声明内容", "同意提示", EXPECTED_LOCAL_DELIVERY_MESSAGE, "教程内容"],
        )
        self.assertIs(live.sent_replies[2][0], live.ws)
        self.assertEqual(
            live.context_manager.delivery_attempts["4502119251258018232"]["status"],
            "completed",
        )

    async def test_pending_shipment_order_uses_card_api_when_configured(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["local-code"])
        live.card_api_client = FakeCardApiClient(
            {
                "card": "api-code",
                "redeemUrl": "https://team.example.com/redeem/api-code",
            }
        )
        live.delivery_mailer = FakeDeliveryMailer()
        disable_delivery_flow(live)
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
            }
        )
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        handled = await live.handle_delivery_order_event(
            websocket=None,
            order_id="4502119251258018232",
            chat_id="59337851250",
            buyer_user_id="2217743439103",
            item_id="1031102986958",
        )

        self.assertTrue(handled)
        self.assertEqual(live.card_api_client.calls, ["4502119251258018232"])
        self.assertEqual(live.card_secret_store.calls, [])
        self.assertEqual(
            live.sent_replies[0][2],
            "🚀 发货成功，请查收：\n\n卡密链接：\nhttps://team.example.com/redeem/api-code",
        )
        self.assertNotIn("兑换链接", live.sent_replies[0][2])
        self.assertEqual(
            live.context_manager.delivery_attempts["4502119251258018232"]["assigned_secret"],
            "https://team.example.com/redeem/api-code",
        )

    async def test_forced_redelivery_regenerates_card_and_sends_only_card_message(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.context_manager.upsert_delivery_attempt(
            "4502119251258018232",
            chat_id="59337851250",
            item_id="1031102986958",
            buyer_user_id="2217743439103",
            status="out_of_stock",
            assigned_secret="old-card-link",
            last_error="卡密接口返回库存不足",
        )
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["local-code"])
        live.card_api_client = FakeCardApiClient(
            {
                "card": "new-api-code",
                "redeemUrl": "https://team.example.com/redeem/new-api-code",
            }
        )
        live.delivery_mailer = FakeDeliveryMailer()
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
                "paymentTime": "2026-03-15 17:20:00",
            }
        )
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        with patch("main.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            handled = await live.handle_delivery_order_event(
                websocket=None,
                order_id="4502119251258018232",
                chat_id="59337851250",
                buyer_user_id="2217743439103",
                item_id="1031102986958",
                force=True,
                regenerate_secret=True,
                send_delivery_flow=False,
            )

        self.assertTrue(handled)
        self.assertEqual(live.card_api_client.calls, ["4502119251258018232"])
        self.assertEqual(
            live.sent_replies,
            [
                (
                    "59337851250",
                    "2217743439103",
                    "🚀 发货成功，请查收：\n\n卡密链接：\nhttps://team.example.com/redeem/new-api-code",
                )
            ],
        )
        sleep_mock.assert_not_awaited()
        self.assertEqual(
            live.context_manager.delivery_attempts["4502119251258018232"]["assigned_secret"],
            "https://team.example.com/redeem/new-api-code",
        )

    async def test_card_api_out_of_stock_sends_buyer_processing_notice_and_records_failure_card(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["local-code"])
        live.card_api_client = FakeCardApiClient(
            error=CardApiOutOfStockError("卡密接口返回库存不足")
        )
        live.delivery_mailer = FakeDeliveryMailer()
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
            }
        )
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        handled = await live.handle_delivery_order_event(
            websocket=None,
            order_id="4502119251258018232",
            chat_id="59337851250",
            buyer_user_id="2217743439103",
            item_id="1031102986958",
        )

        self.assertTrue(handled)
        self.assertEqual(live.card_api_client.calls, ["4502119251258018232"])
        self.assertEqual(live.card_secret_store.calls, [])
        self.assertEqual(
            live.sent_replies,
            [
                (
                    "59337851250",
                    "2217743439103",
                    "您好，卡密库存不足，订单正在处理中，请稍等商家上线处理。",
                )
            ],
        )
        attempt = live.context_manager.delivery_attempts["4502119251258018232"]
        self.assertEqual(attempt["status"], "out_of_stock")
        self.assertEqual(attempt["last_error"], "卡密接口返回库存不足")
        self.assertEqual(attempt["buyer_user_id"], "2217743439103")

    async def test_existing_out_of_stock_attempt_does_not_repeat_buyer_notice(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.context_manager.upsert_delivery_attempt(
            "4502119251258018232",
            chat_id="59337851250",
            item_id="1031102986958",
            buyer_user_id="2217743439103",
            status="out_of_stock",
            last_error="卡密接口返回库存不足",
            delivery_message="您好，卡密库存不足，订单正在处理中，请稍等商家上线处理。",
        )
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["local-code"])
        live.card_api_client = FakeCardApiClient(
            error=CardApiOutOfStockError("卡密接口返回库存不足")
        )
        live.delivery_mailer = FakeDeliveryMailer()
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
            }
        )
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        handled = await live.handle_delivery_order_event(
            websocket=None,
            order_id="4502119251258018232",
            chat_id="59337851250",
            buyer_user_id="2217743439103",
            item_id="1031102986958",
        )

        self.assertTrue(handled)
        self.assertEqual(live.card_api_client.calls, [])
        self.assertEqual(live.sent_replies, [])

    async def test_inflight_order_does_not_repeat_delivery_flow(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.delivery_inflight_order_ids = {"4502119251258018232"}
        live.card_secret_store = FakeCardSecretStore(["local-code"])
        live.card_api_client = FakeCardApiClient(
            {"card": "api-code", "redeemUrl": "https://team.example.com/redeem/api-code"}
        )
        live.delivery_mailer = FakeDeliveryMailer()
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
            }
        )
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        handled = await live.handle_delivery_order_event(
            websocket=None,
            order_id="4502119251258018232",
            chat_id="59337851250",
            buyer_user_id="2217743439103",
            item_id="1031102986958",
        )

        self.assertTrue(handled)
        self.assertEqual(live.platform.calls, [])
        self.assertEqual(live.card_api_client.calls, [])
        self.assertEqual(live.sent_replies, [])

    async def test_out_of_stock_sends_admin_alert_without_buyer_im(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(error=CardSecretOutOfStockError("out_of_stock"))
        live.delivery_mailer = FakeDeliveryMailer()
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
            }
        )
        live.sent_replies = []

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply
        live.clear_delivery_poll_retry_state = lambda chat_id: None
        logged_messages = []
        sink_id = logger.add(logged_messages.append, format="{message}")

        try:
            handled = await live.handle_delivery_order_event(
                websocket=None,
                order_id="4502119251258018232",
                chat_id="59337851250",
                buyer_user_id="2217743439103",
                item_id="1031102986958",
            )
        finally:
            logger.remove(sink_id)

        self.assertTrue(handled)
        self.assertEqual(live.sent_replies, [])
        self.assertEqual(len(live.delivery_mailer.calls), 1)
        self.assertEqual(
            live.context_manager.delivery_attempts["4502119251258018232"]["status"],
            "out_of_stock",
        )
        self.assertTrue(
            any("data/card_secrets/1031102986958.txt" in message for message in logged_messages)
        )

    async def test_existing_assigned_secret_is_reused_without_allocating_another_one(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-2"])
        live.delivery_mailer = FakeDeliveryMailer()
        live.sent_replies = []
        live.context_manager.upsert_delivery_attempt(
            "4502119251258018232",
            chat_id="59337851250",
            status="reserved",
            item_id="1030517415693",
            buyer_user_id="2217743439103",
            assigned_secret="code-1",
        )
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
                "buyerNickname": "buyer-name",
                "itemTitle": "product-title",
                "actualPaid": 15,
                "orderTime": "2026-03-15 17:20:00",
            }
        )

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        handled = await live.handle_delivery_order_event(
            websocket=None,
            order_id="4502119251258018232",
            chat_id="59337851250",
            buyer_user_id="2217743439103",
            item_id="1030517415693",
        )

        self.assertTrue(handled)
        self.assertEqual(live.card_secret_store.calls, [])
        self.assertEqual(
            live.context_manager.delivery_attempts["4502119251258018232"]["status"],
            "completed",
        )

    async def test_failed_attempt_with_assigned_secret_resumes_card_only(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.context_manager.upsert_delivery_attempt(
            "4502119251258018232",
            chat_id="59337851250",
            status="failed",
            item_id="1030517415693",
            buyer_user_id="2217743439103",
            assigned_secret="code-1",
            last_error="sent 1000 (OK); then received 1000 (OK)",
        )
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-2"])
        live.delivery_mailer = FakeDeliveryMailer()
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "待发货",
                "buyerUserId": "2217743439103",
                "paymentTime": "2026-03-15 17:20:00",
            }
        )
        live.sent_replies = []

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "delivery_flow.txt"
            config_path.write_text(
                "\n".join(
                    [
                        "[发货声明]",
                        "声明内容",
                        "",
                        "[默认同意提示]",
                        "同意提示",
                        "",
                        "[卡密发送延迟秒数]",
                        "30",
                        "",
                        "[登录教程]",
                        "教程内容",
                    ]
                ),
                encoding="utf-8",
            )
            live.delivery_flow_config_path = str(config_path)

            async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
                live.sent_replies.append((chat_id, send_user_id, reply_text))

            live.send_text_reply = fake_send_text_reply
            live.clear_delivery_poll_retry_state = lambda chat_id: None

            with patch("main.asyncio.sleep", new=AsyncMock()) as sleep_mock:
                handled = await live.handle_delivery_order_event(
                    websocket=FakeWebSocket(),
                    order_id="4502119251258018232",
                    chat_id="59337851250",
                    buyer_user_id="2217743439103",
                    item_id="1030517415693",
                )

        self.assertTrue(handled)
        self.assertEqual(live.card_secret_store.calls, [])
        self.assertEqual(
            live.sent_replies,
            [("59337851250", "2217743439103", EXPECTED_LOCAL_DELIVERY_MESSAGE)],
        )
        sleep_mock.assert_not_awaited()


class RuleOnlyConfigTests(unittest.TestCase):
    def setUp(self):
        self.project_root = Path(__file__).resolve().parents[1]

    def test_env_example_does_not_require_model_config(self):
        env_example = (self.project_root / ".env.example").read_text(encoding="utf-8")

        self.assertNotIn("API_KEY=", env_example)
        self.assertNotIn("MODEL_BASE_URL=", env_example)
        self.assertNotIn("MODEL_NAME=", env_example)
        self.assertIn("COOKIES_STR=", env_example)

    def test_requirements_do_not_include_openai(self):
        requirements = (self.project_root / "requirements.txt").read_text(encoding="utf-8")

        self.assertNotIn("openai==", requirements)

    def test_dockerfile_copies_local_delivery_runtime_modules(self):
        dockerfile = (self.project_root / "Dockerfile").read_text(encoding="utf-8")

        self.assertIn("browser_cookie_login.py", dockerfile)
        self.assertIn("card_secret_store.py", dockerfile)
        self.assertIn("delivery_mailer.py", dockerfile)

    def test_env_example_contains_local_delivery_config(self):
        env_example = (self.project_root / ".env.example").read_text(encoding="utf-8")

        self.assertIn("ORDER_DELIVERY_ENABLED=", env_example)
        self.assertIn("DELIVERY_CARD_SECRET_DIR=", env_example)
        self.assertNotIn("DELIVERY_REDEEM_LINK=", env_example)
        self.assertIn("ADMIN_ALERT_EMAIL=", env_example)


class DeliveryCandidateExtractionTests(unittest.TestCase):
    def test_extract_delivery_order_candidate_handles_nested_waiting_seller_message(self):
        live = object.__new__(AutoReplyLive)
        message = {
            "1": {
                "2": "59239334446@goofish",
                "10": {
                    "senderUserId": "2217743439103",
                    "reminderContent": "[鎴戝凡浠樻锛岀瓑寰呬綘鍙戣揣]",
                    "reminderUrl": (
                        "https://www.goofish.com/message?itemId=1030517415693"
                        "&bizOrderId=4502119251258018232"
                    ),
                },
            },
            "3": {
                "redReminder": "待卖家发货",
                "redReminderStyle": "1",
            },
            "4": 1773579256853,
        }

        result = live.extract_delivery_order_candidate(message)

        self.assertEqual(
            result,
            {
                "order_id": "4502119251258018232",
                "chat_id": "59239334446",
                "buyer_user_id": "2217743439103",
                "item_id": "1030517415693",
                "status_text": "待卖家发货",
            },
        )

    def test_extract_delivery_order_candidate_ignores_spacing_in_waiting_seller_status(self):
        live = object.__new__(AutoReplyLive)
        message = {
            "1": {
                "2": "59239334446@goofish",
                "10": {
                    "senderUserId": "2217743439103",
                    "reminderContent": "[\u6211\u5df2\u4ed8\u6b3e\uff0c\u7b49\u5f85\u4f60\u53d1\u8d27]",
                    "reminderUrl": (
                        "https://www.goofish.com/message?itemId=1030517415693"
                        "&bizOrderId=4502119251258018232"
                    ),
                },
            },
            "3": {
                "redReminder": "\u7b49 \u5f85\u5356\u5bb6\u53d1\u8d27",
                "redReminderStyle": "1",
            },
            "4": 1773579256853,
        }

        result = live.extract_delivery_order_candidate(message)

        self.assertEqual(
            result,
            {
                "order_id": "4502119251258018232",
                "chat_id": "59239334446",
                "buyer_user_id": "2217743439103",
                "item_id": "1030517415693",
                "status_text": "等 待卖家发货",
            },
        )

    def test_extract_delivery_order_candidate_uses_reminder_content_when_red_reminder_is_missing(self):
        live = object.__new__(AutoReplyLive)
        message = {
            "1": {
                "2": "59239334446@goofish",
                "10": {
                    "senderUserId": "2217743439103",
                    "reminderContent": "[\u6211\u5df2\u4ed8\u6b3e\uff0c\u7b49\u5f85\u4f60\u53d1\u8d27]",
                    "reminderUrl": (
                        "https://www.goofish.com/message?itemId=1030517415693"
                        "&bizOrderId=4502119251258018232"
                    ),
                },
            },
            "3": {},
            "4": 1773579256853,
        }

        result = live.extract_delivery_order_candidate(message)

        self.assertEqual(
            result,
            {
                "order_id": "4502119251258018232",
                "chat_id": "59239334446",
                "buyer_user_id": "2217743439103",
                "item_id": "1030517415693",
                "status_text": "[我已付款，等待你发货]",
            },
        )

    def test_extract_delivery_order_candidate_handles_content_map_update_message(self):
        live = object.__new__(AutoReplyLive)
        message = {
            "1": "4011162701095.PNM",
            "2": "59239334446@goofish",
            "3": 1,
            "4": {
                "_CONTENT_MAP_UPDATE_PRE_dxCard.item.main.exContent.button": (
                    '{"bgColor":"#FAFAFA","borderColor":"#FAFAFA","fontColor":"#C2C2C2",'
                    '"targetUrl":"fleamarket://order_detail?id=2701722324036020395&role=seller",'
                    '"text":"已付款"}'
                ),
                "bizTag": (
                    '{"sourceId":"C2C:3exQJHOTmPU1","taskName":"宸叉媿涓媉鏈粯娆綺鍗栧",'
                    '"materialId":"3exQJHOTmPU1","taskId":"3exQJHOTmPU1"}'
                ),
                "detailNotice": "[鎴戝凡鎷嶄笅锛屽緟浠樻]",
                "extJson": (
                    '{"msgArgs":{"task_id":"3exQJHOTmPU1","source":"im","msg_id":"b5d1fa82680c44f9bdae56c1d19cffae"},'
                    '"quickReply":"1","msgArg1":"MsgCard","updateKey":"59239334446:2701722324036020395:1_not_pay_seller",'
                    '"messageId":"b5d1fa82680c44f9bdae56c1d19cffae","contentType":"26"}'
                ),
                "redReminder": "绛夊緟涔板浠樻",
                "redReminderStyle": "1",
                "reminderContent": "[已付款，待发货]",
                "reminderNotice": "买家已拍下，待付款",
                "reminderTitle": "买家已拍下，待付款",
                "reminderUrl": (
                    "fleamarket://message_chat?itemId=1030517415693&peerUserId=2217743439103"
                    "&sid=59239334446&messageId=b5d1fa82680c44f9bdae56c1d19cffae&adv=no"
                ),
                "senderUserId": "2217743439103",
                "senderUserType": "0",
                "sessionType": "1",
                "updateHead": "true",
            },
            "5": 1773581686041,
        }

        result = live.extract_delivery_order_candidate(message)

        self.assertEqual(
            result,
            {
                "order_id": "2701722324036020395",
                "chat_id": "59239334446",
                "buyer_user_id": "2217743439103",
                "item_id": "1030517415693",
                "status_text": "[已付款，待发货]",
            },
        )

    def test_extract_delivery_poll_chat_id_handles_red_reminder_only_message(self):
        live = object.__new__(AutoReplyLive)
        message = {
            "1": "59239334446@goofish",
            "2": 1,
            "3": {
                "redReminder": "等 待卖家发货",
                "redReminderStyle": "1",
            },
            "4": 1773580382126,
        }

        result = live.extract_delivery_poll_chat_id(message)

        self.assertEqual(result, "59239334446")

    def test_extract_delivery_poll_chat_id_handles_pnm_update_message(self):
        live = object.__new__(AutoReplyLive)
        message = {
            "1": "4007216194645.PNM",
            "2": 1,
            "3": 0,
            "4": "59239334446@goofish",
            "5": 1,
            "6": 1773582854689,
        }

        result = live.extract_delivery_poll_chat_id(message)

        self.assertEqual(result, "59239334446")

    def test_extract_delivery_order_candidate_from_user_message_model_reads_reminder_url(self):
        live = object.__new__(AutoReplyLive)
        model = {
            "message": {
                "cid": "59239334446@goofish",
                "extension": {
                    "reminderContent": "[\u6211\u5df2\u4ed8\u6b3e\uff0c\u7b49\u5f85\u4f60\u53d1\u8d27]",
                    "reminderUrl": (
                        "https://www.goofish.com/message?itemId=1030517415693"
                        "&bizOrderId=4502119251258018232"
                    ),
                },
                "content": {
                    "custom": {},
                },
            }
        }

        result = live.extract_delivery_order_candidate_from_user_message_model(model)

        self.assertEqual(
            result,
            {
                "order_id": "4502119251258018232",
                "chat_id": "59239334446",
                "buyer_user_id": None,
                "item_id": "1030517415693",
                "status_text": "[我已付款，等待你发货]",
            },
        )


class DeliverySyncWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_handle_message_routes_pending_shipment_sync_message_to_local_delivery(self):
        live = object.__new__(AutoReplyLive)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.message_expire_time = 300000
        live.toggle_keywords = ""
        live.manual_mode_conversations = set()
        live.manual_mode_timestamps = {}
        live.manual_mode_timeout = 3600
        live.handle_delivery_pending_response = lambda message_data, websocket: asyncio.sleep(0, result=False)
        live.handle_rule_only_reply = lambda **kwargs: asyncio.sleep(0, result=True)
        live.context_manager = FakeContextManager(has_messages=True)

        calls = []

        async def fake_handle_delivery_order_event(websocket, order_id, chat_id, buyer_user_id, item_id):
            calls.append((order_id, chat_id, buyer_user_id, item_id))
            return True

        live.handle_delivery_order_event = fake_handle_delivery_order_event
        live.request_delivery_message_poll = lambda websocket, chat_id, force=False: asyncio.sleep(0, result=True)
        live.ensure_delivery_message_poll_session = lambda websocket, chat_id, reason: True

        inner_message = {
            "1": {
                "2": "59239334446@goofish",
                "10": {
                    "senderUserId": "2217743439103",
                    "reminderContent": "[我已付款，等待你发货]",
                    "reminderUrl": (
                        "https://www.goofish.com/message?itemId=1030517415693"
                        "&bizOrderId=4502119251258018232"
                    ),
                },
            },
            "3": {
                "redReminder": "待卖家发货",
                "redReminderStyle": "1",
            },
            "4": 1773579256853,
        }
        sync_payload = base64.b64encode(json.dumps(inner_message, ensure_ascii=False).encode("utf-8")).decode("utf-8")
        message_data = {
            "headers": {"mid": "mid-sync-test"},
            "body": {
                "syncPushPackage": {
                    "data": [{"data": sync_payload}],
                }
            },
        }
        websocket = FakeWebSocket()

        await live.handle_message(message_data, websocket)

        self.assertEqual(
            calls,
            [("4502119251258018232", "59239334446", "2217743439103", "1030517415693")],
        )


class DeliveryMessagePollingTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_delivery_message_poll_sends_list_user_messages_request(self):
        live = object.__new__(AutoReplyLive)
        live.delivery_poll_request_timestamps = {}
        live.delivery_poll_request_interval = 5
        live.delivery_messages_poll_limit = 20
        live.delivery_pending_requests = {}
        websocket = FakeWebSocket()

        sent = await live.request_delivery_message_poll(websocket, "59239334446")

        self.assertTrue(sent)
        self.assertEqual(len(websocket.messages), 1)
        payload = json.loads(websocket.messages[0])
        self.assertEqual(payload["lwp"], "/r/MessageManager/listUserMessages")
        self.assertEqual(payload["body"][0], "59239334446@goofish")
        self.assertEqual(payload["body"][3], 20)
        self.assertIn(payload["headers"]["mid"], live.delivery_pending_requests)
        self.assertEqual(
            live.delivery_pending_requests[payload["headers"]["mid"]]["kind"],
            "listUserMessages",
        )

    async def test_handle_delivery_list_user_messages_response_dispatches_order_event(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-1"])
        live.delivery_mailer = FakeDeliveryMailer()
        disable_delivery_flow(live)
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "pending_shipment",
                "buyerUserId": "2217743439103",
                "buyerNickname": "buyer-name",
                "itemTitle": "product-title",
                "actualPaid": 15,
                "orderTime": "2026-03-15 17:20:00",
            }
        )
        live.delivery_message_poll_state = {}
        live.sent_replies = []
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply

        message_data = {
            "body": {
                "userMessageModels": [
                    {
                        "message": {
                            "cid": "59239334446@goofish",
                            "createAt": 1773580382126,
                            "extension": {
                                "reminderContent": "[\u6211\u5df2\u4ed8\u6b3e\uff0c\u7b49\u5f85\u4f60\u53d1\u8d27]",
                                "reminderUrl": (
                                    "https://www.goofish.com/message?itemId=1030517415693"
                                    "&bizOrderId=4502119251258018232"
                                ),
                            },
                            "content": {
                                "custom": {},
                            },
                        }
                    }
                ]
            }
        }

        handled = await live.handle_delivery_list_user_messages_response(message_data, websocket=None)

        self.assertTrue(handled)
        self.assertEqual(
            live.sent_replies,
            [("59239334446", "2217743439103", EXPECTED_LOCAL_DELIVERY_MESSAGE)],
        )

    async def test_handle_delivery_list_user_messages_response_records_panel_history(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.delivery_message_poll_state = {}
        live.delivery_processed_order_ids = set()

        calls = []

        async def fake_handle_delivery_order_event(websocket, order_id, chat_id, buyer_user_id, item_id):
            calls.append((order_id, chat_id, buyer_user_id, item_id))
            return True

        live.handle_delivery_order_event = fake_handle_delivery_order_event

        message_data = {
            "body": {
                "userMessageModels": [
                    {
                        "message": {
                            "cid": "59239334446@goofish",
                            "createAt": 1773580382126,
                            "sender": "2217743439103",
                            "extension": {
                                "senderUserId": "2217743439103",
                                "senderNick": "buyer-name",
                                "reminderContent": "[我已付款，等待你发货]",
                                "reminderUrl": (
                                    "https://www.goofish.com/message?itemId=1030517415693"
                                    "&bizOrderId=4502119251258018232"
                                ),
                            },
                            "content": {"custom": {}},
                        }
                    }
                ]
            }
        }

        handled = await live.handle_delivery_list_user_messages_response(message_data, websocket=None)

        self.assertTrue(handled)
        self.assertEqual(
            live.context_manager.messages,
            [
                {
                    "chat_id": "59239334446",
                    "user_id": "2217743439103",
                    "item_id": "1030517415693",
                    "role": "user",
                    "content": "[我已付款，等待你发货]",
                    "display_name": "buyer-name",
                }
            ],
        )
        self.assertEqual(
            calls,
            [("4502119251258018232", "59239334446", None, "1030517415693")],
        )

    async def test_handle_delivery_list_user_messages_response_dispatches_same_chat_new_order_even_with_old_create_at(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.delivery_message_poll_state = {"59239334446": 1773589999999}
        live.delivery_processed_order_ids = {"4502119251258018232"}

        calls = []

        async def fake_handle_delivery_order_event(websocket, order_id, chat_id, buyer_user_id, item_id):
            calls.append((order_id, chat_id, buyer_user_id, item_id))
            return True

        live.handle_delivery_order_event = fake_handle_delivery_order_event

        message_data = {
            "body": {
                "userMessageModels": [
                    {
                        "message": {
                            "cid": "59239334446@goofish",
                            "createAt": 1773580382126,
                            "extension": {
                                "reminderContent": "[我已付款，等待你发货]",
                                "reminderUrl": (
                                    "https://www.goofish.com/message?itemId=1030517415693"
                                    "&bizOrderId=4502119251258018232"
                                ),
                            },
                            "content": {"custom": {}},
                        }
                    },
                    {
                        "message": {
                            "cid": "59239334446@goofish",
                            "createAt": 1773580382126,
                            "extension": {
                                "reminderContent": "[我已付款，等待你发货]",
                                "reminderUrl": (
                                    "https://www.goofish.com/message?itemId=1030517415693"
                                    "&bizOrderId=5502119251258018233"
                                ),
                            },
                            "content": {"custom": {}},
                        }
                    },
                ]
            }
        }

        handled = await live.handle_delivery_list_user_messages_response(message_data, websocket=None)

        self.assertTrue(handled)
        self.assertEqual(
            calls,
            [("5502119251258018233", "59239334446", None, "1030517415693")],
        )
        self.assertEqual(
            [message["content"] for message in live.context_manager.messages],
            ["[我已付款，等待你发货]", "[我已付款，等待你发货]"],
        )


class HeartbeatResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_handle_heartbeat_response_ignores_non_heartbeat_success_message(self):
        live = object.__new__(AutoReplyLive)
        live.last_heartbeat_response = 0
        live.last_heartbeat_mid = "heartbeat-mid"

        handled = await live.handle_heartbeat_response(
            {
                "code": 200,
                "headers": {
                    "mid": "list-user-messages-mid",
                },
                "body": {
                    "userMessageModels": [],
                },
            }
        )

        self.assertFalse(handled)

    async def test_handle_heartbeat_response_accepts_matching_heartbeat_mid(self):
        live = object.__new__(AutoReplyLive)
        live.last_heartbeat_response = 0
        live.last_heartbeat_mid = "heartbeat-mid"

        handled = await live.handle_heartbeat_response(
            {
                "code": 200,
                "headers": {
                    "mid": "heartbeat-mid",
                },
            }
        )

        self.assertTrue(handled)

    async def test_handle_delivery_pending_response_consumes_pending_list_user_messages_request(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-1"])
        live.delivery_mailer = FakeDeliveryMailer()
        disable_delivery_flow(live)
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "pending_shipment",
                "buyerUserId": "2217743439103",
                "buyerNickname": "buyer-name",
                "itemTitle": "product-title",
                "actualPaid": 15,
                "orderTime": "2026-03-15 17:20:00",
            }
        )
        live.delivery_message_poll_state = {}
        live.delivery_pending_requests = {
            "mid-1": {
                "kind": "listUserMessages",
                "meta": {"chatId": "59239334446"},
            }
        }
        live.sent_replies = []
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply

        message_data = {
            "code": 200,
            "headers": {"mid": "mid-1"},
            "body": {
                "userMessageModels": [
                    {
                        "message": {
                            "cid": "59239334446@goofish",
                            "createAt": 1773580382126,
                            "extension": {
                                "reminderContent": "[\u6211\u5df2\u4ed8\u6b3e\uff0c\u7b49\u5f85\u4f60\u53d1\u8d27]",
                                "reminderUrl": (
                                    "https://www.goofish.com/message?itemId=1030517415693"
                                    "&bizOrderId=4502119251258018232"
                                ),
                            },
                            "content": {"custom": {}},
                        }
                    }
                ]
            }
        }

        handled = await live.handle_delivery_pending_response(message_data, websocket=None)

        self.assertTrue(handled)
        self.assertEqual(live.delivery_pending_requests, {})
        self.assertEqual(
            live.sent_replies,
            [("59239334446", "2217743439103", EXPECTED_LOCAL_DELIVERY_MESSAGE)],
        )

    async def test_handle_delivery_pending_response_keeps_pending_request_for_ack_only_success(self):
        live = object.__new__(AutoReplyLive)
        live.delivery_pending_requests = {
            "mid-ack-only": {
                "kind": "listUserMessages",
                "meta": {"chatId": "59239334446"},
            }
        }
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        retry_calls = []

        def fake_schedule(websocket, chat_id, reason):
            retry_calls.append((chat_id, reason))

        live.schedule_delivery_message_poll_retry = fake_schedule
        live.ensure_delivery_message_poll_session = lambda websocket, chat_id, reason: None

        handled = await live.handle_delivery_pending_response(
            {
                "headers": {"mid": "mid-ack-only", "code": 200},
                "body": {},
            },
            websocket=None,
        )

        self.assertTrue(handled)
        self.assertEqual(retry_calls, [])
        self.assertIn("mid-ack-only", live.delivery_pending_requests)

    async def test_handle_delivery_pending_response_accepts_list_user_messages_with_lwp(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-1"])
        live.delivery_mailer = FakeDeliveryMailer()
        disable_delivery_flow(live)
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "pending_shipment",
                "buyerUserId": "2217743439103",
                "buyerNickname": "buyer-name",
                "itemTitle": "product-title",
                "actualPaid": 15,
                "orderTime": "2026-03-15 17:20:00",
            }
        )
        live.delivery_message_poll_state = {}
        live.delivery_pending_requests = {
            "mid-lwp": {
                "kind": "listUserMessages",
                "meta": {"chatId": "59239334446"},
            }
        }
        live.sent_replies = []
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply

        handled = await live.handle_delivery_pending_response(
            {
                "headers": {"mid": "mid-lwp", "code": 200},
                "lwp": "/r/MessageManager/listUserMessages",
                "body": {
                    "userMessageModels": [
                        {
                            "message": {
                                "cid": "59239334446@goofish",
                                "createAt": 1773580382126,
                                "extension": {
                                    "reminderContent": "[\u6211\u5df2\u4ed8\u6b3e\uff0c\u7b49\u5f85\u4f60\u53d1\u8d27]",
                                    "reminderUrl": (
                                        "https://www.goofish.com/message?itemId=1030517415693"
                                        "&bizOrderId=4502119251258018232"
                                    ),
                                },
                                "content": {"custom": {}},
                            }
                        }
                    ]
                },
            },
            websocket=None,
        )

        self.assertTrue(handled)
        self.assertEqual(live.delivery_pending_requests, {})
        self.assertEqual(
            live.sent_replies,
            [("59239334446", "2217743439103", EXPECTED_LOCAL_DELIVERY_MESSAGE)],
        )

    async def test_handle_delivery_pending_response_schedules_retry_when_list_user_messages_is_ignored(self):
        live = object.__new__(AutoReplyLive)
        live.delivery_pending_requests = {
            "mid-ignored": {
                "kind": "listUserMessages",
                "meta": {"chatId": "59239334446"},
            }
        }
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        retry_calls = []
        session_calls = []

        def fake_schedule(websocket, chat_id, reason):
            retry_calls.append((chat_id, reason))

        def fake_ensure(websocket, chat_id, reason):
            session_calls.append((chat_id, reason))

        live.schedule_delivery_message_poll_retry = fake_schedule
        live.ensure_delivery_message_poll_session = fake_ensure

        handled = await live.handle_delivery_pending_response(
            {
                "headers": {"mid": "mid-ignored", "code": 200},
                "body": {"userMessageModels": []},
            },
            websocket=None,
        )

        self.assertTrue(handled)
        self.assertEqual(retry_calls, [("59239334446", "ignored_response")])
        self.assertEqual(session_calls, [("59239334446", "ignored_response")])

    async def test_request_delivery_message_poll_force_bypasses_dedup_interval(self):
        live = object.__new__(AutoReplyLive)
        live.delivery_poll_request_timestamps = {"59239334446": 9999999999}
        live.delivery_poll_request_interval = 60
        live.delivery_messages_poll_limit = 20
        live.delivery_pending_requests = {}
        websocket = FakeWebSocket()

        sent = await live.request_delivery_message_poll(websocket, "59239334446", force=True)

        self.assertTrue(sent)
        self.assertEqual(len(websocket.messages), 1)


class DeliveryPollSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_ensure_delivery_message_poll_session_repeats_requests_until_timeout(self):
        live = object.__new__(AutoReplyLive)
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.delivery_poll_session_tasks = {}
        live.delivery_poll_session_interval = 0.01
        live.delivery_poll_session_timeout = 0.08
        poll_calls = []

        async def fake_request_delivery_message_poll(websocket, chat_id, force=False):
            poll_calls.append((chat_id, force))
            return True

        live.request_delivery_message_poll = fake_request_delivery_message_poll

        live.ensure_delivery_message_poll_session(websocket=None, chat_id="59239334446", reason="test")
        await asyncio.sleep(0.14)

        self.assertGreaterEqual(len(poll_calls), 2)
        self.assertTrue(all(call[0] == "59239334446" for call in poll_calls))
        self.assertTrue(all(call[1] for call in poll_calls))
        self.assertEqual(live.delivery_poll_session_tasks, {})

    async def test_clear_delivery_poll_retry_state_cancels_active_poll_session(self):
        live = object.__new__(AutoReplyLive)
        live.delivery_poll_retry_counts = {"59239334446": 1}
        live.delivery_poll_retry_tasks = {}
        live.delivery_poll_session_tasks = {}

        retry_task = asyncio.create_task(asyncio.sleep(10))
        session_task = asyncio.create_task(asyncio.sleep(10))
        live.delivery_poll_retry_tasks["59239334446"] = retry_task
        live.delivery_poll_session_tasks["59239334446"] = session_task

        live.clear_delivery_poll_retry_state("59239334446")
        await asyncio.sleep(0)

        self.assertNotIn("59239334446", live.delivery_poll_retry_counts)
        self.assertNotIn("59239334446", live.delivery_poll_retry_tasks)
        self.assertNotIn("59239334446", live.delivery_poll_session_tasks)
        self.assertTrue(retry_task.cancelled())
        self.assertTrue(session_task.cancelled())

    async def test_pending_shipment_signal_resets_poll_session_and_retry_budget(self):
        live = object.__new__(AutoReplyLive)
        live.delivery_poll_retry_counts = {"59239334446": 3}
        live.delivery_poll_retry_tasks = {}
        live.delivery_poll_session_tasks = {
            "59239334446": asyncio.create_task(asyncio.sleep(10))
        }
        live.delivery_poll_request_timestamps = {}
        live.delivery_poll_request_interval = 5
        live.delivery_messages_poll_limit = 20
        live.delivery_pending_requests = {}
        live.delivery_log_prefix = "[DeliveryBridge]"

        websocket = FakeWebSocket()
        old_task = live.delivery_poll_session_tasks["59239334446"]

        live.clear_delivery_poll_retry_state("59239334446")
        restarted = live.ensure_delivery_message_poll_session(
            websocket=websocket,
            chat_id="59239334446",
            reason="pending_shipment_signal",
        )
        await asyncio.sleep(0)

        self.assertTrue(restarted)
        self.assertNotIn("59239334446", live.delivery_poll_retry_counts)
        self.assertTrue(old_task.cancelled() or old_task.done())
        self.assertIn("59239334446", live.delivery_poll_session_tasks)
        live.clear_delivery_poll_retry_state("59239334446")

    async def test_handle_delivery_pending_response_reads_success_code_from_headers(self):
        live = object.__new__(AutoReplyLive)
        live.context_manager = FakeContextManager(has_messages=True)
        live.myid = "seller-1"
        live.delivery_enabled = True
        live.delivery_log_prefix = "[DeliveryBridge]"
        live.card_secret_store = FakeCardSecretStore(["code-1"])
        live.delivery_mailer = FakeDeliveryMailer()
        disable_delivery_flow(live)
        live.platform = FakePlatformApis(
            {
                "orderId": "4502119251258018232",
                "orderStatus": 2,
                "orderStatusText": "pending_shipment",
                "buyerUserId": "2217743439103",
                "buyerNickname": "buyer-name",
                "itemTitle": "product-title",
                "actualPaid": 15,
                "orderTime": "2026-03-15 17:20:00",
            }
        )
        live.delivery_message_poll_state = {}
        live.delivery_pending_requests = {
            "mid-headers-code": {
                "kind": "listUserMessages",
                "meta": {"chatId": "59239334446"},
            }
        }
        live.sent_replies = []
        live.clear_delivery_poll_retry_state = lambda chat_id: None

        async def fake_send_text_reply(websocket, chat_id, send_user_id, reply_text):
            live.sent_replies.append((chat_id, send_user_id, reply_text))

        live.send_text_reply = fake_send_text_reply

        message_data = {
            "headers": {"mid": "mid-headers-code", "code": 200},
            "body": {
                "userMessageModels": [
                    {
                        "message": {
                            "cid": "59239334446@goofish",
                            "createAt": 1773580382126,
                            "extension": {
                                "reminderContent": "[\u6211\u5df2\u4ed8\u6b3e\uff0c\u7b49\u5f85\u4f60\u53d1\u8d27]",
                                "reminderUrl": (
                                    "https://www.goofish.com/message?itemId=1030517415693"
                                    "&bizOrderId=4502119251258018232"
                                ),
                            },
                            "content": {"custom": {}},
                        }
                    }
                ]
            }
        }

        handled = await live.handle_delivery_pending_response(message_data, websocket=None)

        self.assertTrue(handled)
        self.assertEqual(live.delivery_pending_requests, {})
        self.assertEqual(
            live.sent_replies,
            [("59239334446", "2217743439103", EXPECTED_LOCAL_DELIVERY_MESSAGE)],
        )


if __name__ == "__main__":
    unittest.main()
