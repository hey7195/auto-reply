import os
import tempfile
import unittest

from context_manager import ChatContextManager


class DeliveryAttemptTests(unittest.TestCase):
    def test_upsert_delivery_attempt_records_status_and_timestamps(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            manager.upsert_delivery_attempt(
                order_id="4502119251258018232",
                chat_id="59337851250",
                status="reserved",
                assigned_secret="code-1",
            )

            attempt = manager.get_delivery_attempt("4502119251258018232")

            self.assertIsNotNone(attempt)
            self.assertEqual(attempt["order_id"], "4502119251258018232")
            self.assertEqual(attempt["chat_id"], "59337851250")
            self.assertEqual(attempt["status"], "reserved")
            self.assertEqual(attempt["assigned_secret"], "code-1")

    def test_upsert_delivery_attempt_updates_existing_row(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            manager.upsert_delivery_attempt(
                order_id="4502119251258018232",
                chat_id="59337851250",
                status="reserved",
            )
            manager.upsert_delivery_attempt(
                order_id="4502119251258018232",
                chat_id="59337851250",
                status="completed",
                im_sent_at="2026-03-15T18:01:00",
                delivery_message="https://example.com/redeem/code",
            )

            attempt = manager.get_delivery_attempt("4502119251258018232")

            self.assertEqual(attempt["status"], "completed")
            self.assertEqual(attempt["im_sent_at"], "2026-03-15T18:01:00")
            self.assertEqual(attempt["delivery_message"], "https://example.com/redeem/code")

    def test_upsert_delivery_attempt_persists_local_delivery_fields(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)

            manager.upsert_delivery_attempt(
                order_id="4502119251258018232",
                chat_id="59337851250",
                status="completed",
                item_id="1030517415693",
                buyer_user_id="2217743439103",
                assigned_secret="code-1",
                alert_sent_at="2026-03-17T12:00:00",
            )

            attempt = manager.get_delivery_attempt("4502119251258018232")

            self.assertEqual(attempt["item_id"], "1030517415693")
            self.assertEqual(attempt["buyer_user_id"], "2217743439103")
            self.assertEqual(attempt["assigned_secret"], "code-1")
            self.assertEqual(attempt["alert_sent_at"], "2026-03-17T12:00:00")

    def test_list_delivery_attempts_returns_out_of_stock_failures_with_buyer_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)
            manager.add_message_by_chat(
                "59337851250",
                "2217743439103",
                "1031102986958",
                "user",
                "我已拍下",
                display_name="买家A",
            )
            manager.upsert_delivery_attempt(
                order_id="4502119251258018232",
                chat_id="59337851250",
                item_id="1031102986958",
                buyer_user_id="2217743439103",
                status="out_of_stock",
                last_error="卡密接口返回库存不足",
            )

            attempts = manager.list_delivery_attempts(status="out_of_stock")

            self.assertEqual(len(attempts), 1)
            self.assertEqual(attempts[0]["order_id"], "4502119251258018232")
            self.assertEqual(attempts[0]["buyer_name"], "买家A")
            self.assertEqual(attempts[0]["last_error"], "卡密接口返回库存不足")

    def test_mark_delivery_attempt_handled_updates_status_without_changing_order_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "chat_history.db")
            manager = ChatContextManager(db_path=db_path)
            manager.upsert_delivery_attempt(
                order_id="4502119251258018232",
                chat_id="59337851250",
                buyer_user_id="2217743439103",
                status="out_of_stock",
                last_error="卡密接口返回库存不足",
            )

            updated = manager.mark_delivery_attempt_handled(
                "4502119251258018232",
                status="manual_delivered",
                note="operator handled",
            )

            self.assertTrue(updated)
            attempt = manager.get_delivery_attempt("4502119251258018232")
            self.assertEqual(attempt["status"], "manual_delivered")
            self.assertEqual(attempt["handled_note"], "operator handled")
            self.assertEqual(attempt["buyer_user_id"], "2217743439103")

if __name__ == "__main__":
    unittest.main()
