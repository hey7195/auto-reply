import asyncio
import time
import unittest

from runtime_controller import RuntimeController


class FakeLive:
    def __init__(self):
        self.ws = object()
        self.sent = []
        self.context_manager = None
        self.myid = "seller-1"
        self.auto_reply_enabled = True
        self.connection_restart_flag = False
        self.main_started = False
        self.delivery_calls = []

    async def main(self):
        self.main_started = True
        await asyncio.sleep(10)

    async def send_text_reply(self, websocket, chat_id, send_user_id, reply_text):
        self.sent.append((websocket, chat_id, send_user_id, reply_text))

    async def handle_delivery_order_event(
        self,
        websocket,
        order_id,
        chat_id,
        buyer_user_id,
        item_id,
        force=False,
        regenerate_secret=False,
        send_delivery_flow=True,
    ):
        self.delivery_calls.append(
            (
                websocket,
                order_id,
                chat_id,
                buyer_user_id,
                item_id,
                force,
                regenerate_secret,
                send_delivery_flow,
            )
        )
        return True


class RuntimeControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_auto_reply_enabled_updates_live_runtime(self):
        live = FakeLive()
        controller = RuntimeController(live_factory=lambda: live)

        controller.set_auto_reply_enabled(False)

        self.assertFalse(controller.auto_reply_enabled)
        self.assertFalse(live.auto_reply_enabled)

    async def test_send_manual_reply_uses_current_websocket(self):
        live = FakeLive()
        controller = RuntimeController(live_factory=lambda: live)

        await controller.send_manual_reply("chat-1", "buyer-1", "hello")

        self.assertEqual(live.sent, [(live.ws, "chat-1", "buyer-1", "hello")])

    async def test_send_manual_reply_records_assistant_message_locally(self):
        class FakeContextManager:
            def __init__(self):
                self.messages = []

            def add_message_by_chat(self, chat_id, user_id, item_id, role, content, display_name=None):
                self.messages.append((chat_id, user_id, item_id, role, content))

            def list_conversations(self):
                return [{"chat_id": "chat-1", "item_id": "item-1"}]

        live = FakeLive()
        live.context_manager = FakeContextManager()
        controller = RuntimeController(live_factory=lambda: live)

        await controller.send_manual_reply("chat-1", "buyer-1", "hello")

        self.assertEqual(
            live.context_manager.messages,
            [("chat-1", "seller-1", "item-1", "assistant", "hello")],
        )

    async def test_start_and_stop_updates_status(self):
        live = FakeLive()
        controller = RuntimeController(live_factory=lambda: live)

        await controller.start()
        self.assertEqual(controller.status()["state"], "running")

        await controller.stop()
        self.assertEqual(controller.status()["state"], "stopped")

    async def test_start_does_not_block_on_slow_live_factory(self):
        async def wait_until_started(controller):
            for _ in range(50):
                if controller.status()["state"] == "starting":
                    return
                await asyncio.sleep(0.01)
            self.fail("runtime did not enter starting state")

        def slow_live_factory():
            time.sleep(1)
            return FakeLive()

        controller = RuntimeController(live_factory=slow_live_factory, eager=False)

        start_time = time.monotonic()
        status = await controller.start()
        elapsed = time.monotonic() - start_time
        await wait_until_started(controller)

        self.assertLess(elapsed, 0.5)
        self.assertEqual(status["state"], "starting")

        await controller.stop()

    async def test_background_start_failure_keeps_controller_stopped(self):
        def failing_live_factory():
            raise RuntimeError("token failed")

        controller = RuntimeController(live_factory=failing_live_factory, eager=False)

        await controller.start()
        for _ in range(50):
            status = controller.status()
            if status["state"] == "stopped":
                break
            await asyncio.sleep(0.01)

        self.assertEqual(controller.status()["state"], "stopped")
        self.assertIn("token failed", controller.status()["lastError"])

    async def test_redeliver_order_reuses_recorded_delivery_attempt(self):
        class FakeContextManager:
            def get_delivery_attempt(self, order_id):
                return {
                    "order_id": order_id,
                    "chat_id": "chat-1",
                    "buyer_user_id": "buyer-1",
                    "item_id": "item-1",
                }

        live = FakeLive()
        live.context_manager = FakeContextManager()
        controller = RuntimeController(live_factory=lambda: live)

        response = await controller.redeliver_order("order-1")

        self.assertEqual(response, {"ok": True})
        self.assertEqual(
            live.delivery_calls,
            [(live.ws, "order-1", "chat-1", "buyer-1", "item-1", True, True, False)],
        )

    async def test_redeliver_order_forces_retry_for_failed_attempt(self):
        class FakeContextManager:
            def get_delivery_attempt(self, order_id):
                return {
                    "order_id": order_id,
                    "chat_id": "chat-1",
                    "buyer_user_id": "buyer-1",
                    "item_id": "item-1",
                    "status": "out_of_stock",
                }

        live = FakeLive()
        live.context_manager = FakeContextManager()
        controller = RuntimeController(live_factory=lambda: live)

        response = await controller.redeliver_order("order-1")

        self.assertEqual(response, {"ok": True})
        self.assertEqual(
            live.delivery_calls,
            [(live.ws, "order-1", "chat-1", "buyer-1", "item-1", True, True, False)],
        )

    def test_mark_delivery_manual_delivered_updates_context_status(self):
        class FakeContextManager:
            def __init__(self):
                self.calls = []

            def mark_delivery_attempt_handled(self, order_id, status, note=None):
                self.calls.append((order_id, status, note))
                return True

        live = FakeLive()
        live.context_manager = FakeContextManager()
        controller = RuntimeController(live_factory=lambda: live)

        response = controller.mark_delivery_manual_delivered("order-1")

        self.assertEqual(response, {"ok": True})
        self.assertEqual(
            live.context_manager.calls,
            [("order-1", "manual_delivered", "operator marked manual delivery")],
        )


if __name__ == "__main__":
    unittest.main()
