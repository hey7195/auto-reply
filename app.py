from pathlib import Path
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pydantic import BaseModel

from browser_cookie_login import open_url_in_browser_login_browser
from config_store import ConfigStore
from context_manager import ChatContextManager
from runtime_controller import RuntimeController


class ManualReplyRequest(BaseModel):
    buyerUserId: str
    text: str


def should_open_panel_on_startup():
    return os.getenv("OPEN_PANEL_ON_STARTUP", "True").lower() == "true"


def get_panel_url():
    return os.getenv("PANEL_URL", "http://127.0.0.1:8765/")


def create_app(runtime_controller=None, context_manager=None, config_store=None):
    @asynccontextmanager
    async def lifespan(_app):
        if should_open_panel_on_startup():
            try:
                open_url_in_browser_login_browser(get_panel_url())
            except Exception as error:
                logger.warning(f"后台面板自动打开失败: {error}")
        yield

    app = FastAPI(title="Auto Reply Panel", lifespan=lifespan)
    runtime = runtime_controller or RuntimeController()
    context = context_manager or ChatContextManager()
    settings = config_store or ConfigStore()
    static_dir = Path(__file__).resolve().parent / "web" / "static"

    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/")
    def index():
        index_path = static_dir / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="panel static files not found")
        return FileResponse(str(index_path))

    @app.get("/api/runtime/status")
    def runtime_status():
        return runtime.status()

    @app.post("/api/runtime/start")
    async def runtime_start():
        return await runtime.start()

    @app.post("/api/runtime/stop")
    async def runtime_stop():
        return await runtime.stop()

    @app.post("/api/auto-reply/enable")
    def enable_auto_reply():
        return runtime.set_auto_reply_enabled(True)

    @app.post("/api/auto-reply/disable")
    def disable_auto_reply():
        return runtime.set_auto_reply_enabled(False)

    @app.get("/api/settings")
    def get_settings():
        return settings.load()

    @app.put("/api/settings")
    def put_settings(payload: dict):
        return settings.save(payload)

    @app.get("/api/conversations")
    def conversations():
        return context.list_conversations()

    @app.get("/api/orders")
    def orders():
        return context.list_delivery_attempts(status="out_of_stock")

    @app.get("/api/conversations/{chat_id}/messages")
    def messages(chat_id: str):
        return context.list_messages_by_chat(chat_id)

    @app.delete("/api/conversations/{chat_id}")
    def delete_conversation(chat_id: str):
        deleted = context.delete_conversation_by_chat(chat_id)
        if deleted == 0:
            raise HTTPException(status_code=404, detail="conversation not found")
        return {"ok": True, "deleted": deleted}

    @app.post("/api/conversations/{chat_id}/reply")
    async def reply(chat_id: str, payload: ManualReplyRequest):
        return await runtime.send_manual_reply(chat_id, payload.buyerUserId, payload.text)

    @app.post("/api/orders/{order_id}/redeliver")
    async def redeliver_order(order_id: str):
        try:
            return await runtime.redeliver_order(order_id)
        except RuntimeError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.post("/api/orders/{order_id}/manual-delivered")
    def manual_delivered(order_id: str):
        updated = context.mark_delivery_attempt_handled(
            order_id,
            status="manual_delivered",
            note="operator marked manual delivery",
        )
        if not updated:
            raise HTTPException(status_code=404, detail="delivery attempt not found")
        return {"ok": True}

    @app.post("/api/orders/{order_id}/mark-handled")
    def mark_handled(order_id: str):
        updated = context.mark_delivery_attempt_handled(
            order_id,
            status="handled",
            note="operator marked handled",
        )
        if not updated:
            raise HTTPException(status_code=404, detail="delivery attempt not found")
        return {"ok": True}

    return app


app = create_app()
