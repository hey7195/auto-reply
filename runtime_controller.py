import asyncio
import os

from dotenv import load_dotenv

from main import AutoReplyLive, prepare_startup_cookie_string


class RuntimeController:
    def __init__(self, live_factory=None, eager=None):
        self.live_factory = live_factory or self._default_live_factory
        if eager is None:
            eager = live_factory is not None
        self.live = self.live_factory() if eager else None
        self.task = None
        self.startup_task = None
        self.auto_reply_enabled = True
        self.last_error = ""

    async def start(self):
        if self.task and not self.task.done():
            return self.status()
        if self.startup_task and not self.startup_task.done():
            return self.status()
        if self.live is None:
            self.last_error = ""
            self.startup_task = asyncio.create_task(self._start_live())
            await asyncio.sleep(0)
            return self.status()
        self.last_error = ""
        self.live.auto_reply_enabled = self.auto_reply_enabled
        self.task = asyncio.create_task(self.live.main())
        await asyncio.sleep(0)
        return self.status()

    async def _start_live(self):
        try:
            self.live = await asyncio.to_thread(self.live_factory)
            self.live.auto_reply_enabled = self.auto_reply_enabled
            self.task = asyncio.create_task(self.live.main())
        except Exception as error:
            self.last_error = str(error)
        finally:
            self.startup_task = None

    async def stop(self):
        if self.startup_task and not self.startup_task.done():
            self.startup_task.cancel()
            try:
                await self.startup_task
            except asyncio.CancelledError:
                pass
            self.startup_task = None
        if self.live:
            self.live.connection_restart_flag = False
            websocket = getattr(self.live, "ws", None)
            if websocket and hasattr(websocket, "close"):
                close_result = websocket.close()
                if asyncio.iscoroutine(close_result):
                    await close_result
            for task in list(getattr(self.live, "delivery_completion_tasks", {}).values()):
                if task and not task.done():
                    task.cancel()
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        self.task = None
        return self.status()

    def status(self):
        if self.startup_task and not self.startup_task.done():
            state = "starting"
        else:
            state = "running" if self.task and not self.task.done() else "stopped"
        running = bool(self.task and not self.task.done())
        return {
            "state": state,
            "autoReplyEnabled": self.auto_reply_enabled,
            "connected": bool(getattr(self.live, "ws", None)),
            "lastError": self.last_error,
        }

    def set_auto_reply_enabled(self, enabled):
        self.auto_reply_enabled = bool(enabled)
        if self.live:
            self.live.auto_reply_enabled = self.auto_reply_enabled
        return self.status()

    async def send_manual_reply(self, chat_id, buyer_user_id, text):
        if self.live is None:
            raise RuntimeError("platform runtime is not started")
        websocket = getattr(self.live, "ws", None)
        if websocket is None:
            raise RuntimeError("platform websocket is not connected")
        await self.live.send_text_reply(websocket, chat_id, buyer_user_id, text)
        self._record_manual_reply(chat_id, text)
        return {"ok": True}

    async def redeliver_order(self, order_id):
        if self.live is None:
            raise RuntimeError("platform runtime is not started")
        websocket = getattr(self.live, "ws", None)
        if websocket is None:
            raise RuntimeError("platform websocket is not connected")
        context_manager = getattr(self.live, "context_manager", None)
        if context_manager is None:
            raise RuntimeError("chat context is not available")
        attempt = context_manager.get_delivery_attempt(order_id)
        if not attempt:
            raise RuntimeError("delivery attempt not found")
        await self.live.handle_delivery_order_event(
            websocket=websocket,
            order_id=attempt.get("order_id") or order_id,
            chat_id=attempt.get("chat_id"),
            buyer_user_id=attempt.get("buyer_user_id"),
            item_id=attempt.get("item_id"),
            force=True,
            regenerate_secret=True,
            send_delivery_flow=False,
        )
        return {"ok": True}

    def mark_delivery_manual_delivered(self, order_id):
        return self._mark_delivery_attempt(
            order_id,
            "manual_delivered",
            "operator marked manual delivery",
        )

    def mark_delivery_handled(self, order_id):
        return self._mark_delivery_attempt(
            order_id,
            "handled",
            "operator marked handled",
        )

    def _mark_delivery_attempt(self, order_id, status, note):
        context_manager = getattr(self.live, "context_manager", None) if self.live else None
        if context_manager is None:
            raise RuntimeError("chat context is not available")
        updated = context_manager.mark_delivery_attempt_handled(order_id, status=status, note=note)
        if not updated:
            raise RuntimeError("delivery attempt not found")
        return {"ok": True}

    def _default_live_factory(self):
        if os.path.exists(".env"):
            load_dotenv()
        if os.path.exists(".env.example"):
            load_dotenv(".env.example")
        return AutoReplyLive(prepare_startup_cookie_string())

    def _record_manual_reply(self, chat_id, text):
        context_manager = getattr(self.live, "context_manager", None)
        if context_manager is None:
            return

        item_id = ""
        for conversation in context_manager.list_conversations():
            if conversation.get("chat_id") == chat_id:
                item_id = conversation.get("item_id") or ""
                break

        context_manager.add_message_by_chat(
            chat_id,
            getattr(self.live, "myid", "") or "",
            item_id,
            "assistant",
            text,
        )
