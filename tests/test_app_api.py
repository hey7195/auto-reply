import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import create_app
from config_store import ConfigStore
from context_manager import ChatContextManager


class FakeRuntimeController:
    def __init__(self):
        self.enabled = True
        self.sent = []
        self.context_manager = None
        self.redelivered = []
        self.manual_delivered = []
        self.handled = []

    def status(self):
        return {
            "state": "stopped",
            "autoReplyEnabled": self.enabled,
            "connected": False,
        }

    async def start(self):
        return self.status()

    async def stop(self):
        return self.status()

    def set_auto_reply_enabled(self, enabled):
        self.enabled = bool(enabled)
        return self.status()

    async def send_manual_reply(self, chat_id, buyer_user_id, text):
        self.sent.append((chat_id, buyer_user_id, text))
        if self.context_manager:
            conversations = self.context_manager.list_conversations()
            item_id = conversations[0]["item_id"] if conversations else ""
            self.context_manager.add_message_by_chat(
                chat_id,
                "seller-1",
                item_id,
                "assistant",
                text,
            )
        return {"ok": True}

    async def redeliver_order(self, order_id):
        self.redelivered.append(order_id)
        return {"ok": True}

    def mark_delivery_manual_delivered(self, order_id):
        self.manual_delivered.append(order_id)
        return {"ok": True}

    def mark_delivery_handled(self, order_id):
        self.handled.append(order_id)
        return {"ok": True}


class AppApiTests(unittest.TestCase):
    def test_startup_opens_panel_in_fixed_debug_browser_by_default(self):
        with patch("app.open_url_in_browser_login_browser") as opener_mock:
            with TestClient(
                create_app(
                    runtime_controller=FakeRuntimeController(),
                    context_manager=ChatContextManager(db_path=":memory:"),
                    config_store=ConfigStore(env_path=os.devnull, prompt_dir=tempfile.mkdtemp()),
                )
            ):
                pass

        opener_mock.assert_called_once_with("http://127.0.0.1:8765/")

    def test_startup_can_disable_opening_panel_browser(self):
        with patch.dict(os.environ, {"OPEN_PANEL_ON_STARTUP": "False"}, clear=False), \
             patch("app.open_url_in_browser_login_browser") as opener_mock:
            with TestClient(
                create_app(
                    runtime_controller=FakeRuntimeController(),
                    context_manager=ChatContextManager(db_path=":memory:"),
                    config_store=ConfigStore(env_path=os.devnull, prompt_dir=tempfile.mkdtemp()),
                )
            ):
                pass

        opener_mock.assert_not_called()

    def test_startup_panel_open_failure_does_not_block_app(self):
        with patch("app.open_url_in_browser_login_browser", side_effect=RuntimeError("chrome failed")):
            with TestClient(
                create_app(
                    runtime_controller=FakeRuntimeController(),
                    context_manager=ChatContextManager(db_path=":memory:"),
                    config_store=ConfigStore(env_path=os.devnull, prompt_dir=tempfile.mkdtemp()),
                )
            ) as client:
                response = client.get("/")

        self.assertEqual(response.status_code, 200)

    def test_index_serves_static_control_panel(self):
        client = TestClient(
            create_app(
                runtime_controller=FakeRuntimeController(),
                context_manager=ChatContextManager(db_path=":memory:"),
                config_store=ConfigStore(env_path=os.devnull, prompt_dir=tempfile.mkdtemp()),
            )
        )

        response = client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("自动回复面板", response.text)
        self.assertIn("/static/app.js?v=", response.text)
        self.assertIn("/static/styles.css", response.text)

        css = client.get("/static/styles.css").text
        self.assertIn("overflow-y: auto", css)
        self.assertIn("-webkit-line-clamp", css)

    def test_panel_runtime_status_auto_refreshes_and_explains_connection_state(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        index_html = (static_dir / "index.html").read_text(encoding="utf-8")
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn("setInterval(refreshRuntime", app_js)
        self.assertIn("平台连接", index_html)
        self.assertIn("已连接", app_js)
        self.assertIn("连接中", app_js)
        self.assertIn("未连接", app_js)

    def test_panel_auto_refreshes_conversations_and_selected_messages(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn("setInterval(refreshConversations", app_js)
        self.assertIn("preserveSelection", app_js)
        self.assertIn("refreshSelectedMessages", app_js)

    def test_panel_prefers_conversation_display_name(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn("conversationTitle", app_js)
        self.assertIn("item.display_name", app_js)
        self.assertIn("item.buyer_user_id", app_js)

    def test_panel_supports_enter_to_send_manual_reply(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn('event.key === "Enter"', app_js)
        self.assertIn("event.ctrlKey", app_js)
        self.assertIn("requestSubmit", app_js)

    def test_panel_supports_deleting_selected_conversation(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        index_html = (static_dir / "index.html").read_text(encoding="utf-8")
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn("deleteConversationButton", index_html)
        self.assertIn("deleteSelectedConversation", app_js)
        self.assertIn("DELETE", app_js)
        self.assertIn("confirm(", app_js)
        self.assertIn("state.selected = null", app_js)
        self.assertIn("renderMessages([])", app_js)

    def test_panel_marks_unopened_conversations_unread(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")
        styles = (static_dir / "styles.css").read_text(encoding="utf-8")

        self.assertIn("seenConversationActivity", app_js)
        self.assertIn("conversationActivityKey", app_js)
        self.assertIn("isConversationUnread", app_js)
        self.assertIn("markConversationRead", app_js)
        self.assertIn("conversation unread", app_js)
        self.assertIn("conversation-unread-dot", app_js)
        self.assertIn(".conversation.unread", styles)

    def test_panel_uses_operational_dashboard_layout(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        index_html = (static_dir / "index.html").read_text(encoding="utf-8")
        styles = (static_dir / "styles.css").read_text(encoding="utf-8")
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn('class="topbar-status"', index_html)
        self.assertNotIn('id="runtimeText"', index_html)
        self.assertNotIn('class="status-strip"', index_html)
        self.assertIn('id="connectionBadge"', index_html)
        self.assertIn('class="panel-actions"', index_html)
        self.assertIn("reply-bar", index_html)
        self.assertIn('class="settings-section"', index_html)
        self.assertNotIn("deliveryRedeemLink", index_html)
        self.assertNotIn("兑换链接", index_html)
        self.assertIn("styles.css?v=20260627-right-delivery", index_html)
        self.assertIn("20260627-right-delivery", index_html)
        self.assertIn("connectionBadge", app_js)
        self.assertIn("stateBadge", app_js)
        self.assertIn("autoReplyBadge", app_js)
        self.assertNotIn("deliveryRedeemLink", app_js)
        self.assertNotIn("runtimeText", app_js)
        self.assertIn("position: sticky", styles)
        self.assertIn("height: 100vh", styles)
        self.assertIn("overflow: hidden", styles)
        self.assertIn("min-height: 0", styles)
        self.assertIn(".status-badge", styles)
        self.assertIn(".danger", styles)
        self.assertIn(".reply-bar", styles)
        self.assertIn(".app-shell", styles)
        self.assertIn(".topbar-status", styles)

    def test_panel_renders_delivery_failure_cards(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        index_html = (static_dir / "index.html").read_text(encoding="utf-8")
        styles = (static_dir / "styles.css").read_text(encoding="utf-8")
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn("failedOrderList", index_html)
        self.assertIn("发货失败", app_js)
        self.assertIn("重新生成卡密", app_js)
        self.assertIn("手动发货", app_js)
        self.assertIn("标记已处理", app_js)
        self.assertIn("/api/orders", app_js)
        self.assertIn("redeliverOrder", app_js)
        self.assertIn(".delivery-card", styles)
        self.assertNotIn("卡密接口返回库存不足</div>", index_html)

    def test_panel_keeps_delivery_failures_in_tall_right_sidebar(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        index_html = (static_dir / "index.html").read_text(encoding="utf-8")
        styles = (static_dir / "styles.css").read_text(encoding="utf-8")

        self.assertIn('class="settings-section delivery-workspace"', index_html)
        self.assertIn("grid-template-areas", styles)
        self.assertIn('"conversations chat settings"', styles)
        self.assertNotIn('"conversations failures failures"', styles)
        self.assertIn("grid-template-rows: minmax(0, 1fr)", styles)
        self.assertIn("grid-template-columns: 1fr", styles)
        self.assertIn(".settings-form", styles)

    def test_panel_guards_refresh_races_and_reports_action_errors(self):
        static_dir = Path(__file__).resolve().parents[1] / "web" / "static"
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn("messageRequestSeq", app_js)
        self.assertIn("refreshConversationsSeq", app_js)
        self.assertIn("error.message", app_js)
        self.assertIn("删除失败", app_js)
        self.assertIn("发送失败", app_js)
        self.assertIn("selectFirstWhenMissing: false", app_js)
        self.assertIn("await refreshConversations();", app_js)
        self.assertNotIn("Promise.all([refreshConversations(), refreshSelectedMessages()])", app_js)

    def test_runtime_settings_messages_and_manual_reply_endpoints(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            env_path = os.path.join(temp_dir, ".env")
            prompt_dir = os.path.join(temp_dir, "prompts")
            context_manager = ChatContextManager(db_path=db_path)
            context_manager.add_message_by_chat("chat-1", "buyer-1", "item-1", "user", "你好")
            config_store = ConfigStore(env_path=env_path, prompt_dir=prompt_dir)
            runtime = FakeRuntimeController()
            runtime.context_manager = context_manager
            client = TestClient(
                create_app(
                    runtime_controller=runtime,
                    context_manager=context_manager,
                    config_store=config_store,
                )
            )

            status = client.get("/api/runtime/status").json()
            self.assertEqual(status["state"], "stopped")

            updated = client.post("/api/auto-reply/disable").json()
            self.assertFalse(updated["autoReplyEnabled"])

            settings = client.put(
                "/api/settings",
                json={
                    "cardApiUrl": "https://api.example.com/cards",
                    "cardApiToken": "secret-token",
                    "welcomeText": "hello",
                    "replyRulesText": "[a]\nb",
                },
            ).json()
            self.assertEqual(settings["cardApiToken"], "")
            self.assertTrue(settings["cardApiTokenConfigured"])

            conversations = client.get("/api/conversations").json()
            self.assertEqual(conversations[0]["chat_id"], "chat-1")
            self.assertIn("display_name", conversations[0])
            self.assertIn("buyer_user_id", conversations[0])

            messages = client.get("/api/conversations/chat-1/messages").json()
            self.assertIn("display_name", messages[0])
            self.assertEqual(messages[0]["content"], "你好")

            response = client.post(
                "/api/conversations/chat-1/reply",
                json={"buyerUserId": "buyer-1", "text": "手动回复"},
            ).json()
            self.assertTrue(response["ok"])
            self.assertEqual(runtime.sent, [("chat-1", "buyer-1", "手动回复")])

            messages_after_reply = client.get("/api/conversations/chat-1/messages").json()
            self.assertEqual(messages_after_reply[-1]["role"], "assistant")
            self.assertEqual(messages_after_reply[-1]["content"], "手动回复")

    def test_order_failure_endpoints_list_and_handle_panel_actions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            context_manager = ChatContextManager(db_path=db_path)
            context_manager.add_message_by_chat(
                "chat-1",
                "buyer-1",
                "item-1",
                "user",
                "我已下单",
                display_name="买家A",
            )
            context_manager.upsert_delivery_attempt(
                order_id="order-1",
                chat_id="chat-1",
                item_id="item-1",
                buyer_user_id="buyer-1",
                status="out_of_stock",
                last_error="卡密接口返回库存不足",
            )
            runtime = FakeRuntimeController()
            client = TestClient(
                create_app(
                    runtime_controller=runtime,
                    context_manager=context_manager,
                    config_store=ConfigStore(env_path=os.devnull, prompt_dir=tempfile.mkdtemp()),
                )
            )

            orders = client.get("/api/orders").json()
            self.assertEqual(len(orders), 1)
            self.assertEqual(orders[0]["status"], "out_of_stock")
            self.assertEqual(orders[0]["last_error"], "卡密接口返回库存不足")
            self.assertEqual(orders[0]["buyer_name"], "买家A")

            self.assertEqual(client.post("/api/orders/order-1/redeliver").json(), {"ok": True})
            self.assertEqual(runtime.redelivered, ["order-1"])

            self.assertEqual(client.post("/api/orders/order-1/manual-delivered").json(), {"ok": True})
            self.assertEqual(
                context_manager.get_delivery_attempt("order-1")["status"],
                "manual_delivered",
            )

            self.assertEqual(client.post("/api/orders/order-1/mark-handled").json(), {"ok": True})
            self.assertEqual(
                context_manager.get_delivery_attempt("order-1")["status"],
                "handled",
            )

    def test_delete_conversation_endpoint_removes_messages_and_list_entry(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            context_manager = ChatContextManager(db_path=db_path)
            context_manager.add_message_by_chat("chat-1", "buyer-1", "item-1", "user", "hello")
            context_manager.add_message_by_chat("chat-1", "seller-1", "item-1", "assistant", "reply")
            context_manager.add_message_by_chat("chat-2", "buyer-2", "item-2", "user", "keep")
            client = TestClient(
                create_app(
                    runtime_controller=FakeRuntimeController(),
                    context_manager=context_manager,
                    config_store=ConfigStore(env_path=os.devnull, prompt_dir=tempfile.mkdtemp()),
                )
            )

            response = client.delete("/api/conversations/chat-1")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"ok": True, "deleted": 2})
            self.assertEqual(client.get("/api/conversations/chat-1/messages").json(), [])
            self.assertEqual(
                [conversation["chat_id"] for conversation in client.get("/api/conversations").json()],
                ["chat-2"],
            )

    def test_delete_missing_conversation_endpoint_returns_404(self):
        client = TestClient(
            create_app(
                runtime_controller=FakeRuntimeController(),
                context_manager=ChatContextManager(db_path=":memory:"),
                config_store=ConfigStore(env_path=os.devnull, prompt_dir=tempfile.mkdtemp()),
            )
        )

        response = client.delete("/api/conversations/missing-chat")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "conversation not found")


if __name__ == "__main__":
    unittest.main()
