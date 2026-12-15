import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from loguru import logger


class ChatContextManager:
    def __init__(self, max_history=100, db_path="data/chat_history.db"):
        self.max_history = max_history
        self.db_path = db_path
        self._memory_conn = (
            sqlite3.connect(db_path, check_same_thread=False) if db_path == ":memory:" else None
        )
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = self._memory_conn or sqlite3.connect(self.db_path)
        try:
            yield conn
        finally:
            if self._memory_conn is None:
                conn.close()

    def _init_db(self):
        db_dir = os.path.dirname(self.db_path)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir)

        with self._connect() as conn:
            cursor = conn.cursor()

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                    chat_id TEXT,
                    display_name TEXT
                )
                """
            )

            cursor.execute("PRAGMA table_info(messages)")
            columns = [column[1] for column in cursor.fetchall()]
            if "chat_id" not in columns:
                cursor.execute("ALTER TABLE messages ADD COLUMN chat_id TEXT")
            if "display_name" not in columns:
                cursor.execute("ALTER TABLE messages ADD COLUMN display_name TEXT")

            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_user_item ON messages (user_id, item_id)
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chat_id ON messages (chat_id)
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_timestamp ON messages (timestamp)
                """
            )

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS delivery_attempts (
                    order_id TEXT PRIMARY KEY,
                    chat_id TEXT,
                    item_id TEXT,
                    buyer_user_id TEXT,
                    status TEXT,
                    im_sent_at TEXT,
                    assigned_secret TEXT,
                    alert_sent_at TEXT,
                    delivery_message TEXT,
                    last_error TEXT,
                    handled_at TEXT,
                    handled_note TEXT,
                    updated_at TEXT
                )
                """
            )

            cursor.execute("PRAGMA table_info(delivery_attempts)")
            delivery_attempt_columns = [column[1] for column in cursor.fetchall()]
            if "item_id" not in delivery_attempt_columns:
                cursor.execute("ALTER TABLE delivery_attempts ADD COLUMN item_id TEXT")
            if "buyer_user_id" not in delivery_attempt_columns:
                cursor.execute("ALTER TABLE delivery_attempts ADD COLUMN buyer_user_id TEXT")
            if "assigned_secret" not in delivery_attempt_columns:
                cursor.execute("ALTER TABLE delivery_attempts ADD COLUMN assigned_secret TEXT")
            if "alert_sent_at" not in delivery_attempt_columns:
                cursor.execute("ALTER TABLE delivery_attempts ADD COLUMN alert_sent_at TEXT")
            if "delivery_message" not in delivery_attempt_columns:
                cursor.execute("ALTER TABLE delivery_attempts ADD COLUMN delivery_message TEXT")
            if "handled_at" not in delivery_attempt_columns:
                cursor.execute("ALTER TABLE delivery_attempts ADD COLUMN handled_at TEXT")
            if "handled_note" not in delivery_attempt_columns:
                cursor.execute("ALTER TABLE delivery_attempts ADD COLUMN handled_note TEXT")

            conn.commit()
        logger.info(f"聊天历史数据库初始化完成: {self.db_path}")

    def add_message_by_chat(self, chat_id, user_id, item_id, role, content, display_name=None):
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    INSERT INTO messages (
                        user_id, item_id, role, content, timestamp, chat_id, display_name
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        item_id,
                        role,
                        content,
                        datetime.now().isoformat(),
                        chat_id,
                        display_name,
                    ),
                )

                cursor.execute(
                    """
                    SELECT id FROM messages
                    WHERE chat_id = ?
                    ORDER BY id DESC
                    LIMIT ?, 1
                    """,
                    (chat_id, max(int(self.max_history or 100) - 1, 0)),
                )
                oldest_to_keep = cursor.fetchone()
                if oldest_to_keep:
                    cursor.execute(
                        "DELETE FROM messages WHERE chat_id = ? AND id < ?",
                        (chat_id, oldest_to_keep[0]),
                    )

                conn.commit()
            except Exception as error:
                logger.error(f"添加消息到数据库时出错: {error}")
                conn.rollback()

    def has_messages_by_chat(self, chat_id):
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute("SELECT 1 FROM messages WHERE chat_id = ? LIMIT 1", (chat_id,))
                return cursor.fetchone() is not None
            except Exception as error:
                logger.error(f"检查会话历史时出错: {error}")
                return False

    def list_conversations(self, limit=100):
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    SELECT m.chat_id, m.user_id, m.item_id, m.role, m.content, m.timestamp,
                           buyer.user_id AS buyer_user_id, buyer.display_name
                    FROM messages m
                    JOIN (
                        SELECT chat_id, MAX(id) AS max_id
                        FROM messages
                        WHERE chat_id IS NOT NULL AND chat_id != ''
                        GROUP BY chat_id
                    ) latest ON latest.max_id = m.id
                    LEFT JOIN messages buyer ON buyer.id = (
                        SELECT id
                        FROM messages
                        WHERE chat_id = m.chat_id AND role = 'user'
                        ORDER BY id DESC
                        LIMIT 1
                    )
                    ORDER BY m.id DESC
                    LIMIT ?
                    """,
                    (int(limit or 100),),
                )
                return [
                    {
                        "chat_id": row[0],
                        "user_id": row[1],
                        "item_id": row[2],
                        "last_role": row[3],
                        "last_content": row[4],
                        "last_timestamp": row[5],
                        "buyer_user_id": row[6],
                        "display_name": row[7],
                    }
                    for row in cursor.fetchall()
                ]
            except Exception as error:
                logger.error(f"查询会话列表时出错: {error}")
                return []

    def list_messages_by_chat(self, chat_id, limit=200):
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    SELECT id, chat_id, user_id, item_id, role, content, timestamp, display_name
                    FROM messages
                    WHERE chat_id = ?
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (chat_id, int(limit or 200)),
                )
                return [
                    {
                        "id": row[0],
                        "chat_id": row[1],
                        "user_id": row[2],
                        "item_id": row[3],
                        "role": row[4],
                        "content": row[5],
                        "timestamp": row[6],
                        "display_name": row[7],
                    }
                    for row in cursor.fetchall()
                ]
            except Exception as error:
                logger.error(f"查询会话消息时出错: {error}")
                return []

    def delete_conversation_by_chat(self, chat_id):
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
                deleted = cursor.rowcount
                conn.commit()
                return deleted
            except Exception as error:
                logger.error(f"删除会话消息时出错: {error}")
                conn.rollback()
                return 0

    def get_delivery_attempt(self, order_id):
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    SELECT order_id, chat_id, item_id, buyer_user_id, status, im_sent_at,
                           assigned_secret, alert_sent_at, delivery_message, last_error,
                           handled_at, handled_note, updated_at
                    FROM delivery_attempts
                    WHERE order_id = ?
                    LIMIT 1
                    """,
                    (order_id,),
                )
                row = cursor.fetchone()
                if not row:
                    return None
                return {
                    "order_id": row[0],
                    "chat_id": row[1],
                    "item_id": row[2],
                    "buyer_user_id": row[3],
                    "status": row[4],
                    "im_sent_at": row[5],
                    "assigned_secret": row[6],
                    "alert_sent_at": row[7],
                    "delivery_message": row[8],
                    "last_error": row[9],
                    "handled_at": row[10],
                    "handled_note": row[11],
                    "updated_at": row[12],
                }
            except Exception as error:
                logger.error(f"获取发货状态时出错: {error}")
                return None

    def list_delivery_attempts(self, status=None, limit=50):
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                where_sql = ""
                params = []
                if status:
                    where_sql = "WHERE d.status = ?"
                    params.append(status)
                params.append(int(limit or 50))
                cursor.execute(
                    f"""
                    SELECT d.order_id, d.chat_id, d.item_id, d.buyer_user_id, d.status,
                           d.im_sent_at, d.assigned_secret, d.alert_sent_at, d.delivery_message,
                           d.last_error, d.handled_at, d.handled_note, d.updated_at,
                           buyer.display_name
                    FROM delivery_attempts d
                    LEFT JOIN messages buyer ON buyer.id = (
                        SELECT id
                        FROM messages
                        WHERE chat_id = d.chat_id AND role = 'user'
                        ORDER BY id DESC
                        LIMIT 1
                    )
                    {where_sql}
                    ORDER BY d.updated_at DESC
                    LIMIT ?
                    """,
                    tuple(params),
                )
                return [
                    {
                        "order_id": row[0],
                        "chat_id": row[1],
                        "item_id": row[2],
                        "buyer_user_id": row[3],
                        "status": row[4],
                        "im_sent_at": row[5],
                        "assigned_secret": row[6],
                        "alert_sent_at": row[7],
                        "delivery_message": row[8],
                        "last_error": row[9],
                        "handled_at": row[10],
                        "handled_note": row[11],
                        "updated_at": row[12],
                        "buyer_name": row[13] or row[3] or "",
                    }
                    for row in cursor.fetchall()
                ]
            except Exception as error:
                logger.error(f"查询发货状态列表时出错: {error}")
                return []

    def mark_delivery_attempt_handled(self, order_id, status, note=None):
        with self._connect() as conn:
            cursor = conn.cursor()
            handled_at = datetime.now().isoformat()
            try:
                cursor.execute(
                    """
                    UPDATE delivery_attempts
                    SET status = ?, handled_at = ?, handled_note = ?, updated_at = ?
                    WHERE order_id = ?
                    """,
                    (status, handled_at, note, handled_at, order_id),
                )
                conn.commit()
                return cursor.rowcount > 0
            except Exception as error:
                logger.error(f"标记发货状态时出错: {error}")
                conn.rollback()
                return False

    def upsert_delivery_attempt(
        self,
        order_id,
        chat_id=None,
        item_id=None,
        buyer_user_id=None,
        status=None,
        im_sent_at=None,
        assigned_secret=None,
        alert_sent_at=None,
        delivery_message=None,
        last_error=None,
    ):
        with self._connect() as conn:
            cursor = conn.cursor()
            updated_at = datetime.now().isoformat()

            try:
                cursor.execute(
                    """
                    INSERT INTO delivery_attempts (
                        order_id, chat_id, item_id, buyer_user_id, status, im_sent_at,
                        assigned_secret, alert_sent_at, delivery_message, last_error, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(order_id) DO UPDATE SET
                        chat_id = COALESCE(excluded.chat_id, delivery_attempts.chat_id),
                        item_id = COALESCE(excluded.item_id, delivery_attempts.item_id),
                        buyer_user_id = COALESCE(excluded.buyer_user_id, delivery_attempts.buyer_user_id),
                        status = COALESCE(excluded.status, delivery_attempts.status),
                        im_sent_at = COALESCE(excluded.im_sent_at, delivery_attempts.im_sent_at),
                        assigned_secret = COALESCE(excluded.assigned_secret, delivery_attempts.assigned_secret),
                        alert_sent_at = COALESCE(excluded.alert_sent_at, delivery_attempts.alert_sent_at),
                        delivery_message = COALESCE(excluded.delivery_message, delivery_attempts.delivery_message),
                        last_error = COALESCE(excluded.last_error, delivery_attempts.last_error),
                        updated_at = excluded.updated_at
                    """,
                    (
                        order_id,
                        chat_id,
                        item_id,
                        buyer_user_id,
                        status,
                        im_sent_at,
                        assigned_secret,
                        alert_sent_at,
                        delivery_message,
                        last_error,
                        updated_at,
                    ),
                )
                conn.commit()
            except Exception as error:
                logger.error(f"保存发货状态时出错: {error}")
                conn.rollback()
