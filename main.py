import base64
import json
import asyncio
import time
import os
import re
import websockets
from loguru import logger
from dotenv import load_dotenv, set_key
from platform_apis import PlatformApis, PlatformTokenError
import sys
import random
from datetime import datetime, timedelta


from utils.platform_utils import generate_mid, generate_uuid, trans_cookies, generate_device_id, decrypt
from context_manager import ChatContextManager
from auto_reply_config import AutoReplyConfig
from card_api_client import CardApiClient, CardApiOutOfStockError
from card_secret_store import CardSecretOutOfStockError, CardSecretSourceMissingError, CardSecretStore
from delivery_flow_config import DEFAULT_DELIVERY_FLOW_CONFIG_PATH, DeliveryFlowConfig
from delivery_mailer import DeliveryMailer
from browser_cookie_login import (
    BrowserCookieLoginError,
    ensure_browser_login_browser,
    get_missing_required_cookie_keys,
    launch_browser_login_and_sync_env,
)

ORDER_STATUS_MESSAGES = (
    "[我已拍下，待付款]",
    "[我已付款，等待你发货]",
    "[已付款，待发货]",
    "[你已发货]",
    "[你已发货，请等待买家确认收货]",
    "[买家确认收货，交易成功]",
    "[你已确认收货，交易成功]",
    "[你关闭了订单，钱款已原路退回]",
    "[未付款，买家关闭了订单]",
    "[记得及时确认收货]",
    "已发货",
    "有蚂蚁森林能量可领",
)
PENDING_SHIPMENT_SIGNAL_KEYWORDS = (
    "等待卖家发货",
    "待卖家发货",
    "待发货",
    "我已付款，等待你发货",
    "我已付款,等待你发货",
    "已付款，待发货",
    "已付款,待发货",
    "已付款待发货",
    "等待你发货",
)
LIST_USER_MESSAGES_CURSOR = 9007199254740991
INVENTORY_EMPTY_FIRST_CONTACT_MESSAGE = "如果需要请稍后再拍。"
DELIVERY_OUT_OF_STOCK_BUYER_MESSAGE = "您好，卡密库存不足，订单正在处理中，请稍等商家上线处理。"
CARD_API_OUT_OF_STOCK_REASON = "卡密接口返回库存不足"


class AutoReplyLive:
    def __init__(self, cookies_str):
        self.platform = PlatformApis()
        self.base_url = 'wss://wss-goofish.dingtalk.com/'
        self.cookies_str = str(cookies_str or "").strip()
        self.cookies = trans_cookies(self.cookies_str)
        missing_cookies = [cookie_name for cookie_name in ("unb",) if not self.cookies.get(cookie_name)]
        if missing_cookies:
            parsed_keys = ", ".join(sorted(self.cookies.keys())) or "none"
            raise ValueError(
                f"COOKIES_STR 缺少必要 cookie: {', '.join(missing_cookies)}。"
                f"当前解析到的键: {parsed_keys}。请从网页请求头完整复制 Cookie。"
            )
        self.platform.session.cookies.update(self.cookies)  # 鐩存帴浣跨敤 session.cookies.update
        self.myid = self.cookies['unb']
        self.device_id = generate_device_id(self.myid)
        self.context_manager = ChatContextManager()
        
        # 蹇冭烦鐩稿叧閰嶇疆
        self.heartbeat_interval = int(os.getenv("HEARTBEAT_INTERVAL", "15"))
        self.heartbeat_timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "5"))
        self.last_heartbeat_time = 0
        self.last_heartbeat_response = 0
        self.last_heartbeat_mid = None
        self.heartbeat_task = None
        self.ws = None
        
        # Token 刷新相关配置
        self.token_refresh_interval = int(os.getenv("TOKEN_REFRESH_INTERVAL", "3600"))  # 默认 1 小时
        self.token_retry_interval = int(os.getenv("TOKEN_RETRY_INTERVAL", "300"))       # 默认 5 分钟
        self.enable_proactive_token_refresh = (
            os.getenv("ENABLE_PROACTIVE_TOKEN_REFRESH", "True").lower() == "true"
        )
        self.last_token_refresh_time = 0
        self.current_token = None
        self.token_refresh_task = None
        self.connection_restart_flag = False  # 连接重启标志
        
        # 人工接管相关配置
        self.manual_mode_conversations = set()  # 处于人工接管模式的会话 ID
        self.manual_mode_timeout = int(os.getenv("MANUAL_MODE_TIMEOUT", "3600"))  # 默认 1 小时
        self.manual_mode_timestamps = {}  # 记录进入人工模式的时间
        # 消息过期时间配置
        self.message_expire_time = int(os.getenv("MESSAGE_EXPIRE_TIME", "300000"))  # 默认 5 分钟
        
        # 人工接管关键词，从环境变量读取
        self.toggle_keywords = os.getenv("TOGGLE_KEYWORDS", "。")
        
        # 模拟人工输入配置
        self.simulate_human_typing = os.getenv("SIMULATE_HUMAN_TYPING", "False").lower() == "true"
        self.auto_reply_enabled = os.getenv("AUTO_REPLY_ENABLED", "True").lower() == "true"
        self.auto_reply_config = AutoReplyConfig()
        self.delivery_enabled = os.getenv("ORDER_DELIVERY_ENABLED", "False").lower() == "true"
        self.delivery_log_prefix = "[DeliveryBridge]"
        self.card_secret_store = CardSecretStore(
            base_dir=os.getenv("DELIVERY_CARD_SECRET_DIR", "data/card_secrets")
        )
        self.card_api_client = self.build_card_api_client()
        self.delivery_flow_config = DeliveryFlowConfig(
            os.getenv("DELIVERY_FLOW_CONFIG_PATH", DEFAULT_DELIVERY_FLOW_CONFIG_PATH)
        )
        self.delivery_mailer = DeliveryMailer.from_env()
        self.delivery_message_poll_state = {}
        self.delivery_poll_request_timestamps = {}
        self.delivery_poll_request_interval = int(os.getenv("DELIVERY_MESSAGE_POLL_DEDUP_SECONDS", "5"))
        self.delivery_messages_poll_limit = max(1, min(50, int(os.getenv("DELIVERY_MESSAGE_POLL_LIMIT", "20"))))
        self.delivery_pending_requests = {}
        self.delivery_poll_retry_delay = int(os.getenv("DELIVERY_MESSAGE_POLL_RETRY_DELAY_SECONDS", "3"))
        self.delivery_poll_retry_max_attempts = int(os.getenv("DELIVERY_MESSAGE_POLL_RETRY_MAX_ATTEMPTS", "3"))
        self.delivery_poll_retry_counts = {}
        self.delivery_poll_retry_tasks = {}
        self.delivery_poll_session_interval = max(
            0.01,
            float(os.getenv("DELIVERY_MESSAGE_POLL_SESSION_INTERVAL_SECONDS", "20")),
        )
        self.delivery_poll_session_timeout = max(
            self.delivery_poll_session_interval,
            float(os.getenv("DELIVERY_MESSAGE_POLL_SESSION_TIMEOUT_SECONDS", "60")),
        )
        self.delivery_poll_session_tasks = {}
        self.delivery_completion_tasks = {}
        self.delivery_send_websocket_wait_seconds = float(
            os.getenv("DELIVERY_SEND_WEBSOCKET_WAIT_SECONDS", "30")
        )

    def build_card_api_client(self):
        token = str(os.getenv("CARD_API_TOKEN", "") or "").strip()
        api_url = str(os.getenv("CARD_API_URL", "") or "").strip()
        if not token or not api_url:
            return None
        return CardApiClient(
            api_url=api_url,
            token=token,
            source_tag=os.getenv("CARD_API_SOURCE_TAG", "auto_reply"),
            max_uses=os.getenv("CARD_API_MAX_USES", "5"),
            duration_days=os.getenv("CARD_API_DURATION_DAYS", "1"),
            timeout_seconds=os.getenv("CARD_API_TIMEOUT_SECONDS", "15"),
        )

    async def refresh_token(self):
        """refresh_token."""
        try:
            logger.info("开始刷新 Token...")
            
            # 获取新 Token；如果 Cookie 已失效，get_token 内部会直接退出程序
            token_result = self.platform.get_token(self.device_id)
            if 'data' in token_result and 'accessToken' in token_result['data']:
                new_token = token_result['data']['accessToken']
                self.current_token = new_token
                self.last_token_refresh_time = time.time()
                logger.info("Token 刷新成功")
                return new_token
            else:
                self.current_token = None
                logger.error(f"Token 刷新失败: {token_result}")
                return None
                
        except PlatformTokenError:
            self.current_token = None
            raise
        except Exception as e:
            self.current_token = None
            logger.error(f"Token 刷新异常: {str(e)}")
            return None

    async def token_refresh_loop(self):
        """token_refresh_loop."""
        while True:
            try:
                current_time = time.time()
                
                # 检查是否需要刷新 Token
                if current_time - self.last_token_refresh_time >= self.token_refresh_interval:
                    logger.info("Token 即将过期，准备刷新...")
                    
                    new_token = await self.refresh_token()
                    if new_token:
                        logger.info("Token 刷新成功，准备重新建立连接...")
                        # 设置连接重启标志
                        self.connection_restart_flag = True
                        # 关闭当前 WebSocket 连接，触发重连
                        if self.ws:
                            await self.ws.close()
                        break
                    else:
                        logger.error(
                            f"Token 刷新失败，将在 {self.token_retry_interval // 60} 分钟后重试"
                        )
                        await asyncio.sleep(self.token_retry_interval)
                        continue
                
                # 每分钟检查一次
                await asyncio.sleep(60)
                
            except Exception as e:
                logger.error(f"Token 刷新循环出错: {e}")
                await asyncio.sleep(60)

    def start_background_tasks(self, websocket):
        self.heartbeat_task = asyncio.create_task(self.heartbeat_loop(websocket))
        if self.enable_proactive_token_refresh:
            self.token_refresh_task = asyncio.create_task(self.token_refresh_loop())
        else:
            self.token_refresh_task = None

    async def send_msg(self, ws, cid, toid, text):
        text = {
            "contentType": 1,
            "text": {
                "text": text
            }
        }
        text_base64 = str(base64.b64encode(json.dumps(text).encode('utf-8')), 'utf-8')
        msg = {
            "lwp": "/r/MessageSend/sendByReceiverScope",
            "headers": {
                "mid": generate_mid()
            },
            "body": [
                {
                    "uuid": generate_uuid(),
                    "cid": f"{cid}@goofish",
                    "conversationType": 1,
                    "content": {
                        "contentType": 101,
                        "custom": {
                            "type": 1,
                            "data": text_base64
                        }
                    },
                    "redPointPolicy": 0,
                    "extension": {
                        "extJson": "{}"
                    },
                    "ctx": {
                        "appVersion": "1.0",
                        "platform": "web"
                    },
                    "mtags": {},
                    "msgReadStatusSetting": 1
                },
                {
                    "actualReceivers": [
                        f"{toid}@goofish",
                        f"{self.myid}@goofish"
                    ]
                }
            ]
        }
        await ws.send(json.dumps(msg))

    def is_websocket_open(self, websocket):
        if websocket is None:
            return False
        return not bool(getattr(websocket, "closed", False))

    def resolve_websocket(self, fallback_websocket=None):
        current_websocket = getattr(self, "ws", None)
        if self.is_websocket_open(current_websocket):
            return current_websocket
        if self.is_websocket_open(fallback_websocket):
            return fallback_websocket
        return current_websocket or fallback_websocket

    async def wait_for_delivery_websocket(self, fallback_websocket=None):
        if fallback_websocket is None and getattr(self, "ws", None) is None:
            return None
        deadline = time.time() + max(
            0.0,
            float(getattr(self, "delivery_send_websocket_wait_seconds", 30)),
        )
        while True:
            websocket = self.resolve_websocket(fallback_websocket)
            if self.is_websocket_open(websocket) or time.time() >= deadline:
                return websocket
            await asyncio.sleep(0.5)

    async def send_text_reply(self, websocket, chat_id, send_user_id, reply_text):
        if self.simulate_human_typing:
            base_delay = random.uniform(0, 1)
            typing_delay = len(reply_text) * random.uniform(0.1, 0.3)
            total_delay = min(base_delay + typing_delay, 10.0)
            logger.info(f"模拟人工输入，延迟发送 {total_delay:.2f} 秒")
            await asyncio.sleep(total_delay)

        target_websocket = self.resolve_websocket(websocket)
        if target_websocket is None:
            raise RuntimeError("platform websocket is not connected")
        try:
            await self.send_msg(target_websocket, chat_id, send_user_id, reply_text)
        except Exception:
            retry_websocket = self.resolve_websocket(None)
            if retry_websocket is not None and retry_websocket is not target_websocket:
                await self.send_msg(retry_websocket, chat_id, send_user_id, reply_text)
                return
            raise

    def should_resume_delivery_card_only(self, existing_attempt, regenerate_secret, send_delivery_flow):
        if regenerate_secret or not send_delivery_flow or not existing_attempt:
            return False
        if not str(existing_attempt.get("assigned_secret") or "").strip():
            return False
        return existing_attempt.get("status") in {"failed", "reserved"}

    def record_assistant_message(self, chat_id, item_id, content):
        context_manager = getattr(self, "context_manager", None)
        if not context_manager or not content:
            return
        context_manager.add_message_by_chat(
            chat_id,
            getattr(self, "myid", "") or "",
            item_id,
            "assistant",
            content,
        )

    async def send_delivery_text_reply(self, websocket, chat_id, send_user_id, item_id, reply_text):
        await self.send_text_reply(websocket, chat_id, send_user_id, reply_text)
        self.record_assistant_message(chat_id, item_id, reply_text)

    async def handle_rule_only_reply(
        self,
        websocket,
        chat_id,
        send_user_id,
        item_id,
        send_message,
        send_user_name=None,
    ):
        self.auto_reply_config.reload_if_needed()
        is_first_contact = not self.context_manager.has_messages_by_chat(chat_id)
        self.context_manager.add_message_by_chat(
            chat_id,
            send_user_id,
            item_id,
            "user",
            send_message,
            display_name=send_user_name,
        )

        if not getattr(self, "auto_reply_enabled", True):
            logger.info(f"自动回复已暂停，作为留言保存 (会话: {chat_id}, 商品: {item_id})")
            return True

        auto_reply, auto_reply_type = self.auto_reply_config.resolve_reply(send_message, is_first_contact)

        if auto_reply:
            if auto_reply_type == "welcome" and is_first_contact and self.is_card_inventory_empty():
                auto_reply = "\n\n".join([auto_reply.rstrip(), INVENTORY_EMPTY_FIRST_CONTACT_MESSAGE])
            self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", auto_reply)
            logger.info(f"自动回复({auto_reply_type}): {auto_reply}")
            await self.send_text_reply(websocket, chat_id, send_user_id, auto_reply)
            return True

        logger.info(f"未命中规则，作为留言保存 (会话: {chat_id}, 商品: {item_id})")
        return True

    def is_card_inventory_empty(self):
        card_api_client = getattr(self, "card_api_client", None)
        if not card_api_client:
            return False
        try:
            inventory = card_api_client.get_inventory()
        except Exception as error:
            logger.warning(f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} inventory check failed: {error}")
            return False
        return int((inventory or {}).get("available") or 0) <= 0

    def compact_text(self, value):
        return re.sub(r"\s+", "", str(value or ""))

    def normalize_goofish_chat_id(self, chat_id_raw):
        raw = str(chat_id_raw or "").strip()
        if not raw:
            return None
        normalized = raw.split("@")[0]
        return normalized or None

    def normalize_scope_id(self, value):
        if value is None or not isinstance(value, (str, int)):
            return None
        raw_value = str(value).strip()
        if not raw_value:
            return None
        return raw_value.split("@")[0]

    def is_order_status_message(self, content=""):
        normalized_content = self.compact_text(content)
        return any(self.compact_text(msg) in normalized_content for msg in ORDER_STATUS_MESSAGES if normalized_content)

    def is_pending_shipment_signal(self, *values):
        for value in values:
            normalized = self.compact_text(value)
            if normalized and any(keyword in normalized for keyword in PENDING_SHIPMENT_SIGNAL_KEYWORDS):
                return True
        return False

    def safe_json_loads(self, value):
        if isinstance(value, dict):
            return value
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = json.loads(value)
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None

    def decode_base64_json(self, value):
        if not value:
            return None
        raw = str(value)
        missing = len(raw) % 4
        if missing:
            raw += "=" * (4 - missing)
        try:
            decoded = base64.b64decode(raw).decode("utf-8")
            parsed = json.loads(decoded)
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None

    def extract_order_id_from_text(self, text):
        match = re.search(r"\b(\d{15,30})\b", str(text or ""))
        return match.group(1) if match else None

    def extract_order_status_from_biz_tag(self, raw_biz_tag):
        parsed = self.safe_json_loads(raw_biz_tag)
        if not parsed:
            return ""
        return str(parsed.get("taskName") or "").strip()

    def extract_ids_from_url(self, url):
        raw = str(url or "")
        order_match = re.search(r"[?&](?:id|orderId|bizOrderId)=(\d{15,30})", raw)
        item_match = re.search(r"[?&]itemId=(\d+)", raw)
        return (
            order_match.group(1) if order_match else None,
            item_match.group(1) if item_match else None,
        )

    def extract_ids_from_ext_json(self, raw_ext_json):
        parsed = self.safe_json_loads(raw_ext_json)
        order_id = None
        item_id = None
        if not parsed:
            return order_id, item_id

        update_key = parsed.get("updateKey")
        if update_key:
            for part in str(update_key).split(":"):
                candidate = str(part or "").strip()
                if re.fullmatch(r"\d{15,30}", candidate):
                    order_id = candidate
                    break

        if not order_id and (parsed.get("orderId") or parsed.get("bizOrderId")):
            order_id = self.extract_order_id_from_text(parsed.get("orderId") or parsed.get("bizOrderId"))

        if parsed.get("itemId"):
            item_id = str(parsed.get("itemId")).strip() or None

        return order_id, item_id

    def extract_ids_from_card_payload(self, payload):
        if not isinstance(payload, dict):
            return None, None

        order_id = self.extract_order_id_from_text(
            payload.get("tip", {}).get("argInfo", {}).get("args", {}).get("orderId")
        )
        item_id = None

        target_urls = [
            payload.get("dxCard", {}).get("item", {}).get("main", {}).get("targetUrl"),
            payload.get("dxCard", {}).get("item", {}).get("main", {}).get("exContent", {}).get("button", {}).get("targetUrl"),
            payload.get("dynamicOperation", {}).get("changeContent", {}).get("dxCard", {}).get("item", {}).get("main", {}).get("targetUrl"),
            payload.get("dynamicOperation", {}).get("changeContent", {}).get("dxCard", {}).get("item", {}).get("main", {}).get("exContent", {}).get("button", {}).get("targetUrl"),
        ]

        for url in target_urls:
            url_order_id, url_item_id = self.extract_ids_from_url(url)
            if not order_id and url_order_id:
                order_id = url_order_id
            if not item_id and url_item_id:
                item_id = url_item_id

        return order_id, item_id

    def build_delivery_candidate(self, chat_id, order_id, buyer_user_id=None, item_id=None, status_text=""):
        if not chat_id or not order_id:
            return None
        return {
            "order_id": order_id,
            "chat_id": chat_id,
            "buyer_user_id": buyer_user_id,
            "item_id": item_id,
            "status_text": status_text,
        }

    def track_delivery_pending_request(self, mid, kind, meta=None):
        if not mid:
            return
        pending = getattr(self, "delivery_pending_requests", None)
        if pending is None:
            self.delivery_pending_requests = {}
            pending = self.delivery_pending_requests
        pending[str(mid)] = {
            "kind": str(kind),
            "meta": meta or {},
            "sent_at": datetime.now().isoformat(),
        }

    def get_delivery_pending_request(self, mid):
        pending = getattr(self, "delivery_pending_requests", None) or {}
        if not mid:
            return None
        return pending.get(str(mid))

    def remove_delivery_pending_request(self, mid):
        pending = getattr(self, "delivery_pending_requests", None) or {}
        if not mid:
            return None
        return pending.pop(str(mid), None)

    def clear_delivery_poll_retry_state(self, chat_id):
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id:
            return
        retry_counts = getattr(self, "delivery_poll_retry_counts", None) or {}
        retry_counts.pop(normalized_chat_id, None)
        retry_tasks = getattr(self, "delivery_poll_retry_tasks", None) or {}
        task = retry_tasks.pop(normalized_chat_id, None)
        if task and not task.done():
            task.cancel()
        session_tasks = getattr(self, "delivery_poll_session_tasks", None) or {}
        session_task = session_tasks.pop(normalized_chat_id, None)
        if session_task and not session_task.done():
            session_task.cancel()

    async def send_ws_json(self, websocket, message, pending_kind=None, pending_meta=None):
        websocket = self.resolve_websocket(websocket)
        if websocket is None:
            return None
        headers = dict(message.get("headers") or {})
        mid = headers.get("mid") or generate_mid()
        message["headers"] = {**headers, "mid": mid}
        if pending_kind:
            self.track_delivery_pending_request(mid, pending_kind, pending_meta)
        await websocket.send(json.dumps(message))
        return mid

    def extract_delivery_order_candidate(self, message):
        if not isinstance(message, dict):
            return None

        message_scope = message.get("1") if isinstance(message.get("1"), dict) else {}
        reminder_scope = message_scope.get("10") if isinstance(message_scope.get("10"), dict) else {}
        if not reminder_scope and isinstance(message.get("4"), dict):
            reminder_scope = message.get("4")
        if not reminder_scope:
            return None
        top_level_state = message.get("3") if isinstance(message.get("3"), dict) else {}
        reminder = str(top_level_state.get("redReminder") or reminder_scope.get("redReminder") or "").strip()
        reminder_content = str(
            reminder_scope.get("reminderContent")
            or reminder_scope.get("detailNotice")
            or ""
        ).strip()
        order_status = self.extract_order_status_from_biz_tag(reminder_scope.get("bizTag"))
        if not (
            self.is_pending_shipment_signal(reminder, reminder_content, order_status)
            or self.is_order_status_message(reminder_content)
        ):
            return None

        raw_chat_id = message_scope.get("2") if message_scope else message.get("2")
        chat_id = self.normalize_goofish_chat_id(raw_chat_id)
        buyer_user_id = self.normalize_scope_id(reminder_scope.get("senderUserId"))

        order_id = None
        item_id = None

        ext_order_id, ext_item_id = self.extract_ids_from_ext_json(reminder_scope.get("extJson"))
        order_id = ext_order_id or order_id
        item_id = ext_item_id or item_id

        url_order_id, url_item_id = self.extract_ids_from_url(reminder_scope.get("reminderUrl"))
        order_id = order_id or url_order_id
        item_id = item_id or url_item_id

        msg6 = message_scope.get("6") if isinstance(message_scope.get("6"), dict) else {}
        msg63 = msg6.get("3") if isinstance(msg6.get("3"), dict) else {}
        card_payload = self.safe_json_loads(msg63.get("5"))
        card_order_id, card_item_id = self.extract_ids_from_card_payload(card_payload)
        order_id = order_id or card_order_id
        item_id = item_id or card_item_id

        if message_scope:
            status_text = reminder or reminder_content or order_status
        else:
            status_text = reminder_content or reminder or order_status

        return self.build_delivery_candidate(
            chat_id=chat_id,
            order_id=order_id,
            buyer_user_id=buyer_user_id,
            item_id=item_id,
            status_text=status_text,
        )

    def extract_delivery_poll_chat_id(self, message):
        if not isinstance(message, dict):
            return None
        message_type = message.get("1")
        reminder_scope = message.get("3") if isinstance(message.get("3"), dict) else {}
        reminder = str(reminder_scope.get("redReminder") or "").strip()
        if self.is_pending_shipment_signal(reminder):
            raw_chat_id = message.get("1") if not isinstance(message.get("1"), dict) else message.get("2")
            return self.normalize_goofish_chat_id(raw_chat_id)

        if isinstance(message_type, str) and message_type.endswith(".PNM"):
            return self.normalize_goofish_chat_id(message.get("4"))

        return None

    def extract_delivery_order_candidate_from_user_message_model(self, model):
        message = model.get("message") if isinstance(model, dict) else None
        if not isinstance(message, dict):
            return None

        chat_id = self.normalize_goofish_chat_id(message.get("cid"))
        extension = message.get("extension") if isinstance(message.get("extension"), dict) else {}
        content_scope = message.get("content") if isinstance(message.get("content"), dict) else {}
        custom_scope = content_scope.get("custom") if isinstance(content_scope.get("custom"), dict) else {}
        reminder_content = str(
            extension.get("reminderContent")
            or custom_scope.get("summary")
            or content_scope.get("text")
            or ""
        ).strip()
        order_status = self.extract_order_status_from_biz_tag(extension.get("bizTag"))
        if not (
            self.is_pending_shipment_signal(reminder_content, order_status)
            or self.is_order_status_message(reminder_content)
        ):
            return None

        order_id = None
        item_id = None

        ext_order_id, ext_item_id = self.extract_ids_from_ext_json(extension.get("extJson"))
        order_id = ext_order_id or order_id
        item_id = ext_item_id or item_id

        url_order_id, url_item_id = self.extract_ids_from_url(extension.get("reminderUrl"))
        order_id = order_id or url_order_id
        item_id = item_id or url_item_id

        card_payload = self.decode_base64_json(custom_scope.get("data"))
        card_order_id, card_item_id = self.extract_ids_from_card_payload(card_payload)
        order_id = order_id or card_order_id
        item_id = item_id or card_item_id

        return self.build_delivery_candidate(
            chat_id=chat_id,
            order_id=order_id,
            buyer_user_id=None,
            item_id=item_id,
            status_text=reminder_content or order_status,
        )

    def extract_panel_message_from_user_message_model(self, model):
        message = model.get("message") if isinstance(model, dict) else None
        if not isinstance(message, dict):
            return None

        chat_id = self.normalize_goofish_chat_id(message.get("cid"))
        if not chat_id:
            return None

        extension = message.get("extension") if isinstance(message.get("extension"), dict) else {}
        content_scope = message.get("content") if isinstance(message.get("content"), dict) else {}
        custom_scope = content_scope.get("custom") if isinstance(content_scope.get("custom"), dict) else {}
        content = str(
            extension.get("reminderContent")
            or custom_scope.get("summary")
            or content_scope.get("text")
            or message.get("summary")
            or message.get("text")
            or ""
        ).strip()
        if not content:
            return None

        user_id = self.normalize_scope_id(
            extension.get("senderUserId")
            or message.get("sender")
            or message.get("senderId")
            or message.get("from")
        )
        display_name = str(
            extension.get("senderNick")
            or extension.get("senderNickName")
            or extension.get("reminderTitle")
            or message.get("senderNick")
            or ""
        ).strip()
        role = "assistant" if user_id and user_id == self.myid else "user"

        order_id = None
        item_id = None
        ext_order_id, ext_item_id = self.extract_ids_from_ext_json(extension.get("extJson"))
        order_id = ext_order_id or order_id
        item_id = ext_item_id or item_id

        url_order_id, url_item_id = self.extract_ids_from_url(extension.get("reminderUrl"))
        order_id = order_id or url_order_id
        item_id = item_id or url_item_id

        card_payload = self.decode_base64_json(custom_scope.get("data"))
        card_order_id, card_item_id = self.extract_ids_from_card_payload(card_payload)
        order_id = order_id or card_order_id
        item_id = item_id or card_item_id

        source_id = (
            message.get("id")
            or message.get("msgId")
            or message.get("messageId")
            or model.get("id")
            or model.get("msgId")
            or ""
        )
        create_at = str(message.get("createAt") or "")
        source_key = "|".join(
            str(part or "")
            for part in (chat_id, source_id, create_at, order_id, user_id, role, content)
        )

        return {
            "chat_id": chat_id,
            "user_id": user_id,
            "item_id": item_id,
            "role": role,
            "content": content,
            "display_name": display_name or None,
            "source_key": source_key,
        }

    def record_panel_message_from_user_message_model(self, model):
        panel_message = self.extract_panel_message_from_user_message_model(model)
        if not panel_message:
            return False
        recorded_keys = getattr(self, "panel_recorded_message_keys", None)
        if recorded_keys is None:
            self.panel_recorded_message_keys = set()
            recorded_keys = self.panel_recorded_message_keys
        source_key = panel_message["source_key"]
        if source_key in recorded_keys:
            return False
        self.context_manager.add_message_by_chat(
            panel_message["chat_id"],
            panel_message["user_id"],
            panel_message["item_id"],
            panel_message["role"],
            panel_message["content"],
            display_name=panel_message["display_name"],
        )
        recorded_keys.add(source_key)
        return True

    async def send_list_user_messages(self, websocket, chat_id, cursor=None, limit=None):
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id or websocket is None:
            return False
        safe_limit = limit if limit is not None else getattr(self, "delivery_messages_poll_limit", 20)
        safe_limit = max(1, min(50, int(safe_limit)))
        safe_cursor = cursor if cursor is not None else LIST_USER_MESSAGES_CURSOR
        msg = {
            "lwp": "/r/MessageManager/listUserMessages",
            "headers": {
                "mid": generate_mid()
            },
            "body": [f"{normalized_chat_id}@goofish", False, safe_cursor, safe_limit, False],
        }
        await self.send_ws_json(
            websocket,
            msg,
            pending_kind="listUserMessages",
            pending_meta={"chatId": normalized_chat_id},
        )
        return True

    async def request_delivery_message_poll(self, websocket, chat_id, force=False):
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id:
            return False
        timestamps = getattr(self, "delivery_poll_request_timestamps", None)
        if timestamps is None:
            self.delivery_poll_request_timestamps = {}
            timestamps = self.delivery_poll_request_timestamps
        now = time.time()
        last_request_at = timestamps.get(normalized_chat_id, 0)
        min_interval = getattr(self, "delivery_poll_request_interval", 5)
        if not force and now - last_request_at < min_interval:
            logger.debug(f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} skip duplicate listUserMessages poll: chat_id={normalized_chat_id}")
            return False
        sent = await self.send_list_user_messages(
            websocket,
            normalized_chat_id,
            cursor=LIST_USER_MESSAGES_CURSOR,
            limit=getattr(self, "delivery_messages_poll_limit", 20),
        )
        if sent:
            timestamps[normalized_chat_id] = now
            logger.info(f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} requested listUserMessages: chat_id={normalized_chat_id}")
        return sent

    async def delivery_message_poll_session_loop(self, websocket, chat_id, reason):
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id:
            return
        interval_seconds = max(0.01, float(getattr(self, "delivery_poll_session_interval", 20)))
        timeout_seconds = max(interval_seconds, float(getattr(self, "delivery_poll_session_timeout", 60)))
        deadline = time.time() + timeout_seconds

        try:
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    logger.debug(
                        f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} "
                        f"listUserMessages session expired: chat_id={normalized_chat_id}, reason={reason}"
                    )
                    break
                await asyncio.sleep(min(interval_seconds, remaining))
                if time.time() >= deadline:
                    logger.debug(
                        f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} "
                        f"listUserMessages session expired: chat_id={normalized_chat_id}, reason={reason}"
                    )
                    break
                logger.info(
                    f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} "
                    f"session polling listUserMessages: chat_id={normalized_chat_id}, reason={reason}"
                )
                await self.request_delivery_message_poll(websocket, normalized_chat_id, force=True)
        except asyncio.CancelledError:
            logger.debug(
                f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} "
                f"listUserMessages session cancelled: chat_id={normalized_chat_id}, reason={reason}"
            )
            raise
        except Exception as e:
            logger.warning(
                f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} "
                f"listUserMessages session failed: chat_id={normalized_chat_id}, reason={reason}, error={e}"
            )
        finally:
            session_tasks = getattr(self, "delivery_poll_session_tasks", None) or {}
            current_task = session_tasks.get(normalized_chat_id)
            if current_task is asyncio.current_task():
                session_tasks.pop(normalized_chat_id, None)

    def ensure_delivery_message_poll_session(self, websocket, chat_id, reason):
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id:
            return False
        session_tasks = getattr(self, "delivery_poll_session_tasks", None)
        if session_tasks is None:
            self.delivery_poll_session_tasks = {}
            session_tasks = self.delivery_poll_session_tasks
        current_task = session_tasks.get(normalized_chat_id)
        if current_task and not current_task.done():
            return False
        logger.info(
            f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} "
            f"started listUserMessages session: chat_id={normalized_chat_id}, "
            f"reason={reason}, interval={getattr(self, 'delivery_poll_session_interval', 20)}, "
            f"timeout={getattr(self, 'delivery_poll_session_timeout', 60)}"
        )
        session_tasks[normalized_chat_id] = asyncio.create_task(
            self.delivery_message_poll_session_loop(websocket, normalized_chat_id, reason)
        )
        return True

    async def retry_delivery_message_poll_after_delay(self, websocket, chat_id, attempt, reason):
        try:
            await asyncio.sleep(getattr(self, "delivery_poll_retry_delay", 3))
            logger.info(
                f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} retrying listUserMessages: "
                f"chat_id={chat_id}, attempt={attempt}, reason={reason}"
            )
            await self.request_delivery_message_poll(websocket, chat_id, force=True)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(
                f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} listUserMessages retry failed: "
                f"chat_id={chat_id}, attempt={attempt}, error={e}"
            )
        finally:
            retry_tasks = getattr(self, "delivery_poll_retry_tasks", None) or {}
            current_task = retry_tasks.get(chat_id)
            if current_task and current_task.done():
                retry_tasks.pop(chat_id, None)

    def schedule_delivery_message_poll_retry(self, websocket, chat_id, reason):
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id:
            return
        retry_counts = getattr(self, "delivery_poll_retry_counts", None)
        if retry_counts is None:
            self.delivery_poll_retry_counts = {}
            retry_counts = self.delivery_poll_retry_counts
        retry_tasks = getattr(self, "delivery_poll_retry_tasks", None)
        if retry_tasks is None:
            self.delivery_poll_retry_tasks = {}
            retry_tasks = self.delivery_poll_retry_tasks
        current_task = retry_tasks.get(normalized_chat_id)
        if current_task and not current_task.done():
            return
        attempt = int(retry_counts.get(normalized_chat_id, 0)) + 1
        max_attempts = max(0, int(getattr(self, "delivery_poll_retry_max_attempts", 3)))
        if attempt > max_attempts:
            logger.debug(
                f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} listUserMessages retry exhausted: "
                f"chat_id={normalized_chat_id}, reason={reason}"
            )
            return
        retry_counts[normalized_chat_id] = attempt
        retry_tasks[normalized_chat_id] = asyncio.create_task(
            self.retry_delivery_message_poll_after_delay(websocket, normalized_chat_id, attempt, reason)
        )

    def is_delivery_runtime_enabled(self):
        return bool(getattr(self, "delivery_enabled", False))

    def build_local_delivery_message(self, card_link):
        return "\n".join(
            [
                "🚀 发货成功，请查收：",
                "",
                "卡密链接：",
                str(card_link or "").strip(),
            ]
        )

    def get_delivery_flow_config(self):
        config_path = getattr(self, "delivery_flow_config_path", None)
        if config_path:
            return DeliveryFlowConfig(config_path)
        config = getattr(self, "delivery_flow_config", None)
        if config is None:
            config = DeliveryFlowConfig.__new__(DeliveryFlowConfig)
            config.statement = ""
            config.consent_notice = ""
            config.delay_seconds = 0
            config.tutorial = ""
        else:
            config.reload()
        return config

    def format_refund_deadline(self, order_detail):
        raw_time = str(
            (order_detail or {}).get("paymentTime")
            or (order_detail or {}).get("orderTime")
            or ""
        ).strip()
        for time_format in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return (datetime.strptime(raw_time, time_format) + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                pass
        return (datetime.now() + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")

    def build_consent_notice_message(self, template, order_detail):
        message = str(template or "").strip()
        if not message:
            return ""
        return message.replace("{退款截止时间}", self.format_refund_deadline(order_detail))

    def get_card_secret_file_path(self, item_id):
        file_path = ""
        card_secret_store = getattr(self, "card_secret_store", None)
        if card_secret_store and item_id:
            try:
                file_path = card_secret_store.get_item_file_path(item_id)
            except Exception:
                file_path = ""
        return file_path

    def send_delivery_stock_alert(self, order_id, item_id, chat_id, buyer_user_id, reason):
        mailer = getattr(self, "delivery_mailer", None)
        if not mailer:
            return False
        file_path = self.get_card_secret_file_path(item_id)
        subject = f"发货库存不足 - 商品 {item_id or 'unknown'}"
        content = "\n".join(
            [
                "检测到订单无法自动发货。",
                f"订单号: {order_id or ''}",
                f"商品ID: {item_id or ''}",
                f"会话ID: {chat_id or ''}",
                f"买家ID: {buyer_user_id or ''}",
                f"卡密文件: {file_path}",
                f"原因: {reason}",
            ]
        )
        try:
            return bool(mailer.send_admin_alert(subject, content))
        except Exception as e:
            logger.warning(f"{self.delivery_log_prefix} admin alert failed: order_id={order_id}, error={e}")
            return False

    async def complete_delivery_send(
        self,
        websocket,
        order_id,
        chat_id,
        item_id,
        target_user_id,
        assigned_secret,
        delivery_message,
        tutorial,
        delay_seconds=0,
    ):
        if delay_seconds:
            await asyncio.sleep(delay_seconds)
        send_websocket = await self.wait_for_delivery_websocket(websocket)
        await self.send_delivery_text_reply(send_websocket, chat_id, target_user_id, item_id, delivery_message)
        if tutorial:
            await self.send_delivery_text_reply(send_websocket, chat_id, target_user_id, item_id, tutorial)
        self.context_manager.upsert_delivery_attempt(
            order_id=order_id,
            chat_id=chat_id,
            item_id=item_id,
            buyer_user_id=target_user_id,
            status="completed",
            im_sent_at=datetime.now().isoformat(),
            assigned_secret=assigned_secret,
            delivery_message=delivery_message,
            last_error="",
        )
        logger.info(
            f"{self.delivery_log_prefix} local delivery sent: order_id={order_id}, item_id={item_id}"
        )

    def schedule_delivery_completion(
        self,
        websocket,
        order_id,
        chat_id,
        item_id,
        target_user_id,
        assigned_secret,
        delivery_message,
        tutorial,
        delay_seconds,
    ):
        completion_tasks = getattr(self, "delivery_completion_tasks", None)
        if completion_tasks is None:
            self.delivery_completion_tasks = {}
            completion_tasks = self.delivery_completion_tasks
        order_key = str(order_id or "").strip()
        task = asyncio.create_task(
            self.complete_delivery_send(
                websocket=websocket,
                order_id=order_id,
                chat_id=chat_id,
                item_id=item_id,
                target_user_id=target_user_id,
                assigned_secret=assigned_secret,
                delivery_message=delivery_message,
                tutorial=tutorial,
                delay_seconds=delay_seconds,
            )
        )
        if order_key:
            completion_tasks[order_key] = task

        def cleanup(done_task):
            if order_key:
                current_tasks = getattr(self, "delivery_completion_tasks", None) or {}
                if current_tasks.get(order_key) is done_task:
                    current_tasks.pop(order_key, None)
                in_flight = getattr(self, "delivery_inflight_order_ids", None) or set()
                in_flight.discard(order_key)
            try:
                done_task.result()
            except asyncio.CancelledError:
                return
            except Exception as error:
                self.context_manager.upsert_delivery_attempt(
                    order_id=order_id,
                    chat_id=chat_id,
                    item_id=item_id,
                    buyer_user_id=target_user_id,
                    status="failed",
                    last_error=str(error),
                )
                logger.error(f"{self.delivery_log_prefix} delivery failed: order_id={order_id}, error={error}")

        task.add_done_callback(cleanup)
        return task

    async def handle_delivery_list_user_messages_response(self, message_data, websocket):
        if not self.is_delivery_runtime_enabled():
            return False
        body = message_data.get("body") if isinstance(message_data, dict) else None
        models = body.get("userMessageModels") if isinstance(body, dict) else None
        if not isinstance(models, list) or not models:
            return False

        poll_state = getattr(self, "delivery_message_poll_state", None)
        if poll_state is None:
            self.delivery_message_poll_state = {}
            poll_state = self.delivery_message_poll_state
        processed_order_ids = getattr(self, "delivery_processed_order_ids", None)
        if processed_order_ids is None:
            self.delivery_processed_order_ids = set()
            processed_order_ids = self.delivery_processed_order_ids

        first_message = models[0].get("message") if isinstance(models[0], dict) else {}
        chat_key = self.normalize_goofish_chat_id(first_message.get("cid")) if isinstance(first_message, dict) else None
        if not chat_key:
            return True

        last_processed_at = int(poll_state.get(chat_key, 0) or 0)
        next_last_processed_at = last_processed_at

        for model in sorted(
            models,
            key=lambda entry: int(((entry or {}).get("message") or {}).get("createAt") or 0),
        ):
            message = model.get("message") if isinstance(model, dict) else {}
            create_at = int(message.get("createAt") or 0) if isinstance(message, dict) else 0
            self.record_panel_message_from_user_message_model(model)

            order_candidate = self.extract_delivery_order_candidate_from_user_message_model(model)
            if not order_candidate:
                if create_at and create_at > next_last_processed_at:
                    next_last_processed_at = create_at
                continue

            order_id = order_candidate["order_id"]
            if order_id in processed_order_ids:
                if create_at and create_at > next_last_processed_at:
                    next_last_processed_at = create_at
                continue
            if create_at and create_at <= last_processed_at:
                existing_attempt = self.context_manager.get_delivery_attempt(order_id)
                if existing_attempt and existing_attempt.get("status") in {
                    "completed",
                    "reserved",
                    "out_of_stock",
                    "manual_delivered",
                    "handled",
                }:
                    processed_order_ids.add(order_id)
                    continue
            if create_at and create_at > next_last_processed_at:
                next_last_processed_at = create_at

            handled = await self.handle_delivery_order_event(
                websocket=websocket,
                order_id=order_id,
                chat_id=order_candidate["chat_id"],
                buyer_user_id=order_candidate["buyer_user_id"],
                item_id=order_candidate["item_id"],
            )
            if handled:
                processed_order_ids.add(order_id)

        poll_state[chat_key] = next_last_processed_at
        return True

    async def handle_delivery_pending_response(self, message_data, websocket):
        headers = message_data.get("headers") if isinstance(message_data, dict) else None
        body = message_data.get("body") if isinstance(message_data, dict) else None
        msg_mid = str((headers or {}).get("mid") or "").strip()
        msg_code = None
        if isinstance(headers, dict) and headers.get("code") is not None:
            msg_code = headers.get("code")
        elif isinstance(message_data, dict):
            msg_code = message_data.get("code")
        lwp = message_data.get("lwp") if isinstance(message_data, dict) else None
        pending = self.get_delivery_pending_request(msg_mid) if msg_mid else None
        pending_kind = pending.get("kind") if isinstance(pending, dict) else None
        has_message_models = isinstance(body, dict) and isinstance(body.get("userMessageModels"), list)
        is_list_user_messages_response = (
            pending_kind == "listUserMessages"
            or has_message_models
            or lwp == "/r/MessageManager/listUserMessages"
        )

        if pending_kind == "listUserMessages" and msg_code and msg_code != 200:
            self.remove_delivery_pending_request(msg_mid)
            logger.warning(
                f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} listUserMessages failed: "
                f"code={msg_code}, reason={body.get('reason') if isinstance(body, dict) else None}"
            )
            return True

        if msg_code == 200 and is_list_user_messages_response:
            if pending_kind == "listUserMessages" and not has_message_models:
                logger.debug(
                    f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} "
                    f"listUserMessages ack received, waiting for payload: mid={msg_mid}"
                )
                return True

            handled = await self.handle_delivery_list_user_messages_response(message_data, websocket)
            if pending_kind == "listUserMessages":
                self.remove_delivery_pending_request(msg_mid)
            if not handled:
                if pending_kind == "listUserMessages":
                    pending_chat_id = (pending.get("meta") or {}).get("chatId")
                    self.ensure_delivery_message_poll_session(websocket, pending_chat_id, "ignored_response")
                    self.schedule_delivery_message_poll_retry(websocket, pending_chat_id, "ignored_response")
                logger.debug(
                    f"{getattr(self, 'delivery_log_prefix', '[DeliveryBridge]')} "
                    f"listUserMessages response ignored: mid={msg_mid}"
                )
            return True

        return False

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
        if not self.is_delivery_runtime_enabled():
            return False

        self.clear_delivery_poll_retry_state(chat_id)
        logger.info(f"{self.delivery_log_prefix} order candidate detected: order_id={order_id}, chat_id={chat_id}")

        order_key = str(order_id or "").strip()
        in_flight = getattr(self, "delivery_inflight_order_ids", None)
        if in_flight is None:
            self.delivery_inflight_order_ids = set()
            in_flight = self.delivery_inflight_order_ids
        if order_key in in_flight and not force:
            logger.info(f"{self.delivery_log_prefix} delivery skipped: order already in progress ({order_id})")
            return True
        if order_key:
            in_flight.add(order_key)
        try:
            existing_attempt = self.context_manager.get_delivery_attempt(order_id)
            if existing_attempt and existing_attempt.get("status") in {
                "completed",
                "out_of_stock",
                "manual_delivered",
                "handled",
            } and not force:
                logger.info(
                    f"{self.delivery_log_prefix} delivery skipped: order already "
                    f"{existing_attempt.get('status')} ({order_id})"
                )
                return True

            order_detail = self.platform.query_order_detail_for_delivery(order_id)
            if order_detail.get("orderStatus") != 2:
                self.ensure_delivery_message_poll_session(websocket, chat_id, "order_status_not_pending")
                self.context_manager.upsert_delivery_attempt(
                    order_id=order_id,
                    chat_id=chat_id,
                    item_id=item_id,
                    buyer_user_id=order_detail.get("buyerUserId") or buyer_user_id,
                    status="failed",
                    last_error="not_pending_shipment",
                )
                logger.info(f"{self.delivery_log_prefix} delivery skipped: order not pending shipment ({order_id})")
                return False

            logger.info(f"{self.delivery_log_prefix} order confirmed pending shipment: order_id={order_id}")

            resolved_item_id = str(item_id or order_detail.get("itemId") or "").strip() or None
            target_user_id = order_detail.get("buyerUserId") or buyer_user_id
            if not resolved_item_id:
                alerted = self.send_delivery_stock_alert(
                    order_id=order_id,
                    item_id="",
                    chat_id=chat_id,
                    buyer_user_id=target_user_id,
                    reason="missing_item_id",
                )
                self.context_manager.upsert_delivery_attempt(
                    order_id=order_id,
                    chat_id=chat_id,
                    status="failed",
                    buyer_user_id=target_user_id,
                    alert_sent_at=datetime.now().isoformat() if alerted else None,
                    last_error="missing_item_id",
                )
                logger.warning(f"{self.delivery_log_prefix} delivery skipped: missing item_id ({order_id})")
                return False
            if not target_user_id:
                self.context_manager.upsert_delivery_attempt(
                    order_id=order_id,
                    chat_id=chat_id,
                    item_id=resolved_item_id,
                    status="failed",
                    last_error="missing_buyer_user_id",
                )
                logger.warning(f"{self.delivery_log_prefix} delivery skipped: missing buyer_user_id ({order_id})")
                return False

            assigned_secret = "" if regenerate_secret else str((existing_attempt or {}).get("assigned_secret") or "").strip()
            if not assigned_secret:
                card_api_client = getattr(self, "card_api_client", None)
                if card_api_client:
                    try:
                        generated_card = card_api_client.generate_card(order_id)
                        assigned_secret = str(
                            generated_card.get("redeemUrl") or generated_card.get("card") or ""
                        ).strip()
                        if not assigned_secret:
                            raise CardApiOutOfStockError(CARD_API_OUT_OF_STOCK_REASON)
                    except CardApiOutOfStockError:
                        await self.send_delivery_text_reply(
                            websocket,
                            chat_id,
                            target_user_id,
                            resolved_item_id,
                            DELIVERY_OUT_OF_STOCK_BUYER_MESSAGE,
                        )
                        self.context_manager.upsert_delivery_attempt(
                            order_id=order_id,
                            chat_id=chat_id,
                            item_id=resolved_item_id,
                            buyer_user_id=target_user_id,
                            status="out_of_stock",
                            last_error=CARD_API_OUT_OF_STOCK_REASON,
                            delivery_message=DELIVERY_OUT_OF_STOCK_BUYER_MESSAGE,
                        )
                        logger.warning(
                            f"{self.delivery_log_prefix} card api out of stock: order_id={order_id}, "
                            f"item_id={resolved_item_id}"
                        )
                        return True
                else:
                    try:
                        assigned_secret = self.card_secret_store.reserve_next_secret(resolved_item_id)
                    except (CardSecretSourceMissingError, CardSecretOutOfStockError) as stock_error:
                        expected_file = self.get_card_secret_file_path(resolved_item_id)
                        alerted = self.send_delivery_stock_alert(
                            order_id=order_id,
                            item_id=resolved_item_id,
                            chat_id=chat_id,
                            buyer_user_id=target_user_id,
                            reason=str(stock_error),
                        )
                        self.context_manager.upsert_delivery_attempt(
                            order_id=order_id,
                            chat_id=chat_id,
                            item_id=resolved_item_id,
                            buyer_user_id=target_user_id,
                            status="out_of_stock",
                            alert_sent_at=datetime.now().isoformat() if alerted else None,
                            last_error=str(stock_error),
                        )
                        logger.warning(
                            f"{self.delivery_log_prefix} 库存不可用: order_id={order_id}, "
                            f"item_id={resolved_item_id}, expected_file={expected_file}"
                        )
                        return True

                self.context_manager.upsert_delivery_attempt(
                    order_id=order_id,
                    chat_id=chat_id,
                    item_id=resolved_item_id,
                    buyer_user_id=target_user_id,
                    status="reserved",
                    assigned_secret=assigned_secret,
                    last_error="",
                )
                logger.info(
                    f"{self.delivery_log_prefix} reserved card secret: order_id={order_id}, item_id={resolved_item_id}"
                )

            resume_card_only = self.should_resume_delivery_card_only(
                existing_attempt,
                regenerate_secret=regenerate_secret,
                send_delivery_flow=send_delivery_flow,
            )
            effective_send_delivery_flow = send_delivery_flow and not resume_card_only
            flow_config = self.get_delivery_flow_config()
            delay_seconds = 0
            tutorial = ""
            if effective_send_delivery_flow:
                if flow_config.statement:
                    await self.send_delivery_text_reply(
                        websocket,
                        chat_id,
                        target_user_id,
                        resolved_item_id,
                        flow_config.statement,
                    )
                consent_notice = self.build_consent_notice_message(
                    getattr(flow_config, "consent_notice", ""),
                    order_detail,
                )
                if consent_notice:
                    await self.send_delivery_text_reply(
                        websocket,
                        chat_id,
                        target_user_id,
                        resolved_item_id,
                        consent_notice,
                    )
                delay_seconds = int(flow_config.delay_seconds or 0)
                tutorial = getattr(flow_config, "tutorial", "") or ""
            delivery_message = self.build_local_delivery_message(assigned_secret)
            if delay_seconds > 0:
                self.schedule_delivery_completion(
                    websocket=websocket,
                    order_id=order_id,
                    chat_id=chat_id,
                    item_id=resolved_item_id,
                    target_user_id=target_user_id,
                    assigned_secret=assigned_secret,
                    delivery_message=delivery_message,
                    tutorial=tutorial,
                    delay_seconds=delay_seconds,
                )
                logger.info(
                    f"{self.delivery_log_prefix} scheduled delayed delivery: "
                    f"order_id={order_id}, delay={delay_seconds}"
                )
                return True
            await self.complete_delivery_send(
                websocket=websocket,
                order_id=order_id,
                chat_id=chat_id,
                item_id=resolved_item_id,
                target_user_id=target_user_id,
                assigned_secret=assigned_secret,
                delivery_message=delivery_message,
                tutorial=tutorial,
            )
            return True
        except Exception as e:
            self.context_manager.upsert_delivery_attempt(
                order_id=order_id,
                chat_id=chat_id,
                item_id=item_id,
                buyer_user_id=buyer_user_id,
                status="failed",
                last_error=str(e),
            )
            logger.error(f"{self.delivery_log_prefix} delivery failed: order_id={order_id}, error={e}")
            return False
        finally:
            if order_key:
                completion_tasks = getattr(self, "delivery_completion_tasks", None) or {}
                if order_key not in completion_tasks:
                    in_flight.discard(order_key)

    async def init(self, ws):
        # 每次建连或重连都重新获取 token，避免在存活会话期间主动刷新。
        logger.info("获取连接 Token...")
        await self.refresh_token()
        
        if not self.current_token:
            logger.error("无法获取有效 Token，初始化失败")
            raise Exception("Token 获取失败")
            
        msg = {
            "lwp": "/reg",
            "headers": {
                "cache-header": "app-key token ua wv",
                "app-key": "444e9908a51d1cb236a27862abc769c9",
                "token": self.current_token,
                "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36 DingTalk(2.1.5) OS(Windows/10) Browser(Chrome/133.0.0.0) DingWeb/2.1.5 IMPaaS DingWeb/2.1.5",
                "dt": "j",
                "wv": "im:3,au:3,sy:6",
                "sync": "0,0;0;0;",
                "did": self.device_id,
                "mid": generate_mid()
            }
        }
        await ws.send(json.dumps(msg))
        # 等待一小段时间，确保连接注册完成
        await asyncio.sleep(1)
        msg = {"lwp": "/r/SyncStatus/ackDiff", "headers": {"mid": "5701741704675979 0"}, "body": [
            {"pipeline": "sync", "tooLong2Tag": "PNM,1", "channel": "sync", "topic": "sync", "highPts": 0,
             "pts": int(time.time() * 1000) * 1000, "seq": 0, "timestamp": int(time.time() * 1000)}]}
        await ws.send(json.dumps(msg))
        logger.info("连接注册完成")

    def is_sync_package(self, message_data):
        """Return True when the websocket payload is a sync package."""
        try:
            data_list = message_data["body"]["syncPushPackage"]["data"]
            return isinstance(data_list, list) and len(data_list) > 0
        except Exception:
            return False

    def is_chat_message(self, message):
        """Return True when the decrypted sync payload is a chat message."""
        try:
            reminder_scope = message["1"]["10"]
            return isinstance(reminder_scope, dict)
        except Exception:
            return False

    def is_typing_status(self, message):
        """Return True for typing-status payloads."""
        try:
            return (
                isinstance(message, dict)
                and isinstance(message.get("3"), dict)
                and message["3"].get("needPush") == "false"
            )
        except Exception:
            return False

    def is_bracket_system_message(self, message):
        """Return True for bracketed system prompts like [我已付款，等待你发货]."""
        message_str = str(message or "").strip()
        return bool(message_str) and message_str.startswith("[") and message_str.endswith("]")

    def is_system_message(self, message):
        """Return True for non-user reminder payloads that should not trigger auto reply."""
        try:
            reminder_scope = message["1"]["10"]
        except Exception:
            return False
        sender_type = str(reminder_scope.get("senderUserType") or "").strip()
        return sender_type not in {"", "0"}

    def check_toggle_keywords(self, message):
        """Return True when a seller message should toggle manual mode."""
        content = str(message or "").strip()
        if not content:
            return False
        keywords = [keyword.strip() for keyword in str(self.toggle_keywords or "").split(",") if keyword.strip()]
        return content in keywords

    def enter_manual_mode(self, chat_id):
        """Enable manual mode for a chat."""
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id:
            return
        self.manual_mode_conversations.add(normalized_chat_id)
        self.manual_mode_timestamps[normalized_chat_id] = time.time()

    def exit_manual_mode(self, chat_id):
        """Disable manual mode for a chat."""
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id:
            return
        self.manual_mode_conversations.discard(normalized_chat_id)
        self.manual_mode_timestamps.pop(normalized_chat_id, None)

    def is_manual_mode(self, chat_id):
        """Return True when the chat is still in manual-mode timeout window."""
        normalized_chat_id = self.normalize_goofish_chat_id(chat_id)
        if not normalized_chat_id or normalized_chat_id not in self.manual_mode_conversations:
            return False
        entered_at = float(self.manual_mode_timestamps.get(normalized_chat_id, 0) or 0)
        if entered_at and (time.time() - entered_at) <= self.manual_mode_timeout:
            return True
        self.exit_manual_mode(normalized_chat_id)
        return False

    def toggle_manual_mode(self, chat_id):
        """Toggle manual mode for a chat and return the new mode name."""
        if self.is_manual_mode(chat_id):
            self.exit_manual_mode(chat_id)
            return "auto"
        self.enter_manual_mode(chat_id)
        return "manual"

    async def handle_message(self, message_data, websocket):
        """Handle a websocket message from the platform."""
        try:
            if await self.handle_delivery_pending_response(message_data, websocket):
                return

            try:
                headers = message_data.get("headers") or {}
                if "mid" in headers:
                    ack = {
                        "code": 200,
                        "headers": {
                            "mid": headers.get("mid") or generate_mid(),
                            "sid": headers.get("sid", ""),
                        },
                    }
                    for key in ("app-key", "ua", "dt"):
                        if key in headers:
                            ack["headers"][key] = headers[key]
                    await websocket.send(json.dumps(ack))
            except Exception:
                pass

            if not self.is_sync_package(message_data):
                return

            sync_data = message_data["body"]["syncPushPackage"]["data"][0]
            if "data" not in sync_data:
                logger.debug("sync package missing data")
                return

            try:
                data = sync_data["data"]
                try:
                    decoded = base64.b64decode(data).decode("utf-8")
                    parsed = json.loads(decoded)
                    if isinstance(parsed, dict) and "chatType" not in parsed:
                        message = parsed
                    else:
                        return
                except Exception:
                    message = json.loads(decrypt(data))
            except Exception as error:
                logger.error(f"消息解密失败: {error}")
                return

            try:
                reminder = ((message.get("3") or {}).get("redReminder") or "").strip()
                if reminder == "等待买家付款":
                    user_id = self.normalize_goofish_chat_id(message.get("1"))
                    logger.info(f"等待买家 https://www.goofish.com/personal?userId={user_id} 付款")
                    return
                if reminder == "交易关闭":
                    user_id = self.normalize_goofish_chat_id(message.get("1"))
                    logger.info(f"买家 https://www.goofish.com/personal?userId={user_id} 交易关闭")
                    return
            except Exception:
                pass

            if self.is_delivery_runtime_enabled():
                order_candidate = self.extract_delivery_order_candidate(message)
                if order_candidate:
                    await self.handle_delivery_order_event(
                        websocket=websocket,
                        order_id=order_candidate["order_id"],
                        chat_id=order_candidate["chat_id"],
                        buyer_user_id=order_candidate["buyer_user_id"],
                        item_id=order_candidate["item_id"],
                    )
                    return

                poll_chat_id = self.extract_delivery_poll_chat_id(message)
                if poll_chat_id:
                    self.clear_delivery_poll_retry_state(poll_chat_id)
                    self.ensure_delivery_message_poll_session(websocket, poll_chat_id, "pending_shipment_signal")
                    await self.request_delivery_message_poll(websocket, poll_chat_id, force=True)
                    return

            if self.is_typing_status(message):
                logger.debug("用户正在输入")
                return

            if not self.is_chat_message(message):
                logger.debug("其他非聊天消息")
                logger.debug(f"原始消息: {message}")
                return

            create_time = int(message["1"].get("5") or 0)
            reminder_scope = message["1"]["10"]
            send_user_name = reminder_scope.get("reminderTitle", "")
            send_user_id = str(reminder_scope.get("senderUserId") or "")
            send_message = str(reminder_scope.get("reminderContent") or "")

            if create_time and (time.time() * 1000 - create_time) > self.message_expire_time:
                logger.debug("过期消息丢弃")
                return

            url_info = str(reminder_scope.get("reminderUrl") or "")
            item_id = None
            if "itemId=" in url_info:
                item_id = url_info.split("itemId=")[1].split("&")[0]
            chat_id = self.normalize_goofish_chat_id(message["1"].get("2"))

            if not item_id:
                logger.warning("无法获取商品ID")
                return

            if send_user_id == self.myid:
                logger.debug("检测到卖家消息，检查是否为控制命令")
                if self.check_toggle_keywords(send_message):
                    mode = self.toggle_manual_mode(chat_id)
                    if mode == "manual":
                        logger.info(f"已接管会话 {chat_id} (商品: {item_id})")
                    else:
                        logger.info(f"已恢复会话 {chat_id} 的自动回复 (商品: {item_id})")
                    return

                self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", send_message)
                logger.info(f"卖家人工回复 (会话: {chat_id}, 商品: {item_id}): {send_message}")
                return

            logger.info(
                f"用户: {send_user_name} (ID: {send_user_id}), 商品: {item_id}, 会话: {chat_id}, 消息: {send_message}"
            )

            if self.is_manual_mode(chat_id):
                logger.info(f"会话 {chat_id} 处于人工接管模式，跳过自动回复")
                self.context_manager.add_message_by_chat(
                    chat_id,
                    send_user_id,
                    item_id,
                    "user",
                    send_message,
                    display_name=send_user_name,
                )
                return

            if self.is_bracket_system_message(send_message):
                logger.info(f"检测到系统消息：'{send_message}'，跳过自动回复")
                return

            if self.is_system_message(message):
                logger.debug("系统消息，跳过处理")
                return

            await self.handle_rule_only_reply(
                websocket=websocket,
                chat_id=chat_id,
                send_user_id=send_user_id,
                item_id=item_id,
                send_message=send_message,
                send_user_name=send_user_name,
            )
        except Exception as error:
            logger.error(f"处理消息时发生错误: {error}")
            logger.debug(f"原始消息: {message_data}")

    async def send_heartbeat(self, ws):
        """Send a single heartbeat packet."""
        heartbeat_message = {
            "lwp": "/!",
            "headers": {
                "mid": generate_mid(),
            },
        }
        heartbeat_mid = await self.send_ws_json(ws, heartbeat_message, pending_kind="heartbeat")
        if heartbeat_mid:
            self.last_heartbeat_mid = heartbeat_mid
            self.last_heartbeat_time = time.time()
            logger.debug("心跳包已发送")
        return heartbeat_mid

    async def heartbeat_loop(self, ws):
        """Periodically send heartbeat packets and close on timeout."""
        while True:
            try:
                current_time = time.time()
                if current_time - self.last_heartbeat_time >= self.heartbeat_interval:
                    await self.send_heartbeat(ws)

                if (current_time - self.last_heartbeat_response) > (self.heartbeat_interval + self.heartbeat_timeout):
                    logger.warning("心跳响应超时，可能连接已断开")
                    await ws.close()
                    break

                await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.error(f"心跳循环出错: {error}")
                break

    async def handle_heartbeat_response(self, message_data):
        """Handle websocket heartbeat ack packets."""
        try:
            if not isinstance(message_data, dict):
                return False
            headers = message_data.get("headers") or {}
            msg_mid = headers.get("mid")
            msg_code = headers.get("code") if headers.get("code") is not None else message_data.get("code")
            lwp = message_data.get("lwp")
            pending = self.get_delivery_pending_request(msg_mid) if msg_mid else None
            if (
                msg_code == 200
                and not lwp
                and (
                    (pending or {}).get("kind") == "heartbeat"
                    or msg_mid == getattr(self, "last_heartbeat_mid", None)
                )
            ):
                if (pending or {}).get("kind") == "heartbeat":
                    self.remove_delivery_pending_request(msg_mid)
                self.last_heartbeat_response = time.time()
                self.last_heartbeat_mid = None
                logger.debug("收到心跳响应")
                return True
        except Exception as error:
            logger.error(f"处理心跳响应出错: {error}")
        return False

    async def main(self):
        while True:
            should_reconnect = True
            try:
                self.connection_restart_flag = False
                headers = {
                    "Cookie": self.cookies_str,
                    "Host": "wss-goofish.dingtalk.com",
                    "Connection": "Upgrade",
                    "Pragma": "no-cache",
                    "Cache-Control": "no-cache",
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/133.0.0.0 Safari/537.36"
                    ),
                    "Origin": "https://www.goofish.com",
                    "Accept-Encoding": "gzip, deflate, br, zstd",
                    "Accept-Language": "zh-CN,zh;q=0.9",
                }

                async with websockets.connect(self.base_url, extra_headers=headers) as websocket:
                    self.ws = websocket
                    await self.init(websocket)
                    self.last_heartbeat_time = time.time()
                    self.last_heartbeat_response = time.time()
                    self.start_background_tasks(websocket)

                    async for message in websocket:
                        try:
                            if self.connection_restart_flag:
                                logger.info("检测到连接重启标志，准备重新建立连接")
                                break

                            message_data = json.loads(message)
                            if await self.handle_heartbeat_response(message_data):
                                continue

                            await self.handle_message(message_data, websocket)
                        except json.JSONDecodeError:
                            logger.error("消息解析失败")
                        except Exception as error:
                            logger.error(f"处理消息时发生错误: {error}")
                            logger.debug(f"原始消息: {message}")
            except websockets.exceptions.ConnectionClosed:
                logger.warning("WebSocket连接已关闭")
            except PlatformTokenError as error:
                logger.error(f"认证失败，停止自动重连: {error}")
                should_reconnect = False
                break
            except Exception as error:
                logger.error(f"连接发生错误: {error}")
            finally:
                if self.heartbeat_task:
                    self.heartbeat_task.cancel()
                    try:
                        await self.heartbeat_task
                    except asyncio.CancelledError:
                        pass
                    self.heartbeat_task = None

                if self.token_refresh_task:
                    self.token_refresh_task.cancel()
                    try:
                        await self.token_refresh_task
                    except asyncio.CancelledError:
                        pass
                    self.token_refresh_task = None

                self.ws = None
                if not should_reconnect:
                    return
                if self.connection_restart_flag:
                    logger.info("主动重启连接，立即重连")
                else:
                    logger.info("等待5秒后重连...")
                    await asyncio.sleep(5)


def prepare_startup_cookie_string():
    enable_browser_login = os.getenv("ENABLE_BROWSER_LOGIN_ON_STARTUP", "True").lower() == "true"
    open_browser_on_startup = os.getenv("OPEN_BROWSER_LOGIN_ON_STARTUP", "True").lower() == "true"
    existing_cookie_str = str(os.getenv("COOKIES_STR", "")).strip()

    if not enable_browser_login:
        return existing_cookie_str

    if existing_cookie_str and not get_missing_required_cookie_keys(existing_cookie_str):
        return existing_cookie_str

    if open_browser_on_startup:
        ensure_browser_login_browser()

    logger.info("启动浏览器登录流程...")
    try:
        return launch_browser_login_and_sync_env()
    except BrowserCookieLoginError as error:
        logger.error(f"浏览器登录失败: {error}")
        raise


def check_and_complete_env():
    """check_and_complete_env."""
    # 瀹氫箟鍏抽敭鍙橀噺鍙婂叾榛樿鏃犳晥鍊硷紙鍗犱綅绗︼級
    critical_vars = {
        "COOKIES_STR": "your_cookies_here"
    }
    
    env_path = ".env"
    updated = False
    
    for key, placeholder in critical_vars.items():
        curr_val = os.getenv(key)
        
        # 濡傛灉鍙橀噺鏈缃紝鎴栬€呭€肩瓑浜庡崰浣嶇
        if not curr_val or curr_val == placeholder:
            logger.warning(f"配置项 [{key}] 未设置或仍为默认值，请输入")
            while True:
                val = input(f"请输入 {key}: ").strip()
                if val:
                    # 鏇存柊褰撳墠鐜
                    os.environ[key] = val
                    
                    # 灏濊瘯鎸佷箙鍖栧埌 .env
                    try:
                        # 濡傛灉娌℃湁.env鏂囦欢锛屽厛鍒涘缓
                        if not os.path.exists(env_path):
                            with open(env_path, 'w', encoding='utf-8') as f:
                                pass # Create empty file
                        
                        set_key(env_path, key, val)
                        updated = True
                    except Exception as e:
                        logger.warning(f"无法自动写入 .env 文件，请手动保存: {e}")
                    break
                else:
                    print(f"{key} 不能为空，请重新输入")
    
    if updated:
        logger.info("新的配置已保存并写入 .env 文件")


if __name__ == '__main__':
    # 加载环境变量
    if os.path.exists(".env"):
        load_dotenv()
        logger.info("已加载 .env 配置")
    
    if os.path.exists(".env.example"):
        load_dotenv(".env.example")  # 不会覆盖已存在的变量
        logger.info("已加载 .env.example 默认配置")
    
    # 配置日志级别
    log_level = os.getenv("LOG_LEVEL", "DEBUG").upper()
    logger.remove()  # 移除默认 handler
    logger.add(
        sys.stderr,
        level=log_level,
        format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"
    )
    logger.info(f"日志级别设置为: {log_level}")
    
    # 交互式检查并补全配置
    check_and_complete_env()
    
    cookies_str = prepare_startup_cookie_string()
    autoReplyLive = AutoReplyLive(cookies_str)
    # 常驻进程
    asyncio.run(autoReplyLive.main())
