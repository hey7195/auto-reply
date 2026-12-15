import unittest

from delivery_mailer import DeliveryMailer


class FakeSmtpClient:
    def __init__(self):
        self.login_args = None
        self.messages = []

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, message):
        self.messages.append(message)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class DeliveryMailerTests(unittest.TestCase):
    def test_send_admin_alert_uses_smtp_config_and_recipient(self):
        smtp_client = FakeSmtpClient()

        def fake_factory(host, port, secure):
            self.assertEqual(host, "smtp.example.com")
            self.assertEqual(port, 465)
            self.assertTrue(secure)
            return smtp_client

        mailer = DeliveryMailer(
            smtp_host="smtp.example.com",
            smtp_port=465,
            smtp_secure=True,
            smtp_user="bot@example.com",
            smtp_pass="secret",
            smtp_from="bot@example.com",
            admin_alert_email="owner@example.com",
            smtp_factory=fake_factory,
        )

        result = mailer.send_admin_alert(
            subject="库存不足",
            text="商品 1030517415693 缺货",
        )

        self.assertTrue(result)
        self.assertEqual(smtp_client.login_args, ("bot@example.com", "secret"))
        self.assertEqual(len(smtp_client.messages), 1)
        self.assertEqual(smtp_client.messages[0]["To"], "owner@example.com")

    def test_send_admin_alert_returns_false_when_config_is_missing(self):
        mailer = DeliveryMailer(
            smtp_host="",
            smtp_port=465,
            smtp_secure=True,
            smtp_user="",
            smtp_pass="",
            smtp_from="",
            admin_alert_email="",
        )

        result = mailer.send_admin_alert(
            subject="库存不足",
            text="商品 1030517415693 缺货",
        )

        self.assertFalse(result)


if __name__ == "__main__":
    unittest.main()
