import os
import tempfile
import unittest

from context_manager import ChatContextManager


class ChatContextManagerTests(unittest.TestCase):
    def test_has_messages_by_chat_changes_after_insert(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            self.assertFalse(manager.has_messages_by_chat("chat-1"))

            manager.add_message_by_chat(
                chat_id="chat-1",
                user_id="user-1",
                item_id="item-1",
                role="user",
                content="你好",
            )

            self.assertTrue(manager.has_messages_by_chat("chat-1"))

    def test_list_conversations_returns_latest_message_per_chat(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            manager.add_message_by_chat("chat-1", "buyer-1", "item-1", "user", "第一条")
            manager.add_message_by_chat("chat-2", "buyer-2", "item-2", "user", "另一个会话")
            manager.add_message_by_chat("chat-1", "seller-1", "item-1", "assistant", "最新回复")

            conversations = manager.list_conversations()

            self.assertEqual(conversations[0]["chat_id"], "chat-1")
            self.assertEqual(conversations[0]["last_content"], "最新回复")
            self.assertEqual(conversations[0]["last_role"], "assistant")
            self.assertEqual(conversations[1]["chat_id"], "chat-2")

    def test_list_conversations_keeps_latest_buyer_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            manager.add_message_by_chat(
                "chat-1",
                "buyer-1",
                "item-1",
                "user",
                "hello",
                display_name="Alice",
            )
            manager.add_message_by_chat("chat-1", "seller-1", "item-1", "assistant", "reply")

            conversation = manager.list_conversations()[0]

            self.assertEqual(conversation["display_name"], "Alice")
            self.assertEqual(conversation["buyer_user_id"], "buyer-1")
            self.assertEqual(conversation["chat_id"], "chat-1")

    def test_list_messages_by_chat_returns_ordered_messages(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            manager.add_message_by_chat("chat-1", "buyer-1", "item-1", "user", "你好")
            manager.add_message_by_chat("chat-1", "seller-1", "item-1", "assistant", "欢迎")

            messages = manager.list_messages_by_chat("chat-1")

            self.assertEqual([message["content"] for message in messages], ["你好", "欢迎"])
            self.assertEqual(messages[0]["role"], "user")
            self.assertEqual(messages[1]["role"], "assistant")

    def test_list_messages_by_chat_returns_display_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            manager.add_message_by_chat(
                "chat-1",
                "buyer-1",
                "item-1",
                "user",
                "hello",
                display_name="Alice",
            )

            messages = manager.list_messages_by_chat("chat-1")

            self.assertEqual(messages[0]["display_name"], "Alice")

    def test_delete_conversation_by_chat_removes_only_that_chat(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            manager.add_message_by_chat("chat-1", "buyer-1", "item-1", "user", "hello")
            manager.add_message_by_chat("chat-1", "seller-1", "item-1", "assistant", "reply")
            manager.add_message_by_chat("chat-2", "buyer-2", "item-2", "user", "keep")

            deleted = manager.delete_conversation_by_chat("chat-1")

            self.assertEqual(deleted, 2)
            self.assertEqual(manager.list_messages_by_chat("chat-1"), [])
            self.assertEqual(
                [conversation["chat_id"] for conversation in manager.list_conversations()],
                ["chat-2"],
            )

    def test_add_message_by_chat_keeps_latest_messages_by_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(max_history=2, db_path=db_path)

            manager.add_message_by_chat("chat-1", "buyer-1", "item-1", "user", "first")
            manager.add_message_by_chat("chat-1", "buyer-1", "item-1", "user", "second")
            manager.add_message_by_chat("chat-1", "buyer-1", "item-1", "user", "third")

            messages = manager.list_messages_by_chat("chat-1")

            self.assertEqual([message["content"] for message in messages], ["second", "third"])


if __name__ == "__main__":
    unittest.main()
