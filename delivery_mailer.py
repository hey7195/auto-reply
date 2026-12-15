import os
import smtplib
from email.message import EmailMessage

from loguru import logger


def _parse_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


class DeliveryMailer:
    def __init__(
        self,
        smtp_host="",
        smtp_port=465,
        smtp_secure=True,
        smtp_user="",
        smtp_pass="",
        smtp_from="",
        admin_alert_email="",
        smtp_factory=None,
    ):
        self.smtp_host = str(smtp_host or "").strip()
        self.smtp_port = int(smtp_port or 465)
        self.smtp_secure = bool(smtp_secure)
        self.smtp_user = str(smtp_user or "").strip()
        self.smtp_pass = str(smtp_pass or "")
        self.smtp_from = str(smtp_from or "").strip()
        self.admin_alert_email = str(admin_alert_email or "").strip()
        self.smtp_factory = smtp_factory or self._default_smtp_factory

    @classmethod
    def from_env(cls):
        return cls(
            smtp_host=os.getenv("SMTP_HOST", ""),
            smtp_port=os.getenv("SMTP_PORT", "465"),
            smtp_secure=_parse_bool(os.getenv("SMTP_SECURE", "true"), True),
            smtp_user=os.getenv("SMTP_USER", ""),
            smtp_pass=os.getenv("SMTP_PASS", ""),
            smtp_from=os.getenv("SMTP_FROM", ""),
            admin_alert_email=os.getenv("ADMIN_ALERT_EMAIL", ""),
        )

    def is_configured(self):
        return all(
            [
                self.smtp_host,
                self.smtp_from,
                self.admin_alert_email,
            ]
        )

    def _default_smtp_factory(self, host, port, secure):
        if secure:
            return smtplib.SMTP_SSL(host, port, timeout=15)
        return smtplib.SMTP(host, port, timeout=15)

    def send_admin_alert(self, subject, text):
        if not self.is_configured():
            logger.warning("delivery alert skipped: SMTP or admin email not configured")
            return False

        message = EmailMessage()
        message["Subject"] = str(subject or "").strip() or "发货提醒"
        message["From"] = self.smtp_from
        message["To"] = self.admin_alert_email
        message.set_content(str(text or ""))

        with self.smtp_factory(self.smtp_host, self.smtp_port, self.smtp_secure) as client:
            if self.smtp_user:
                client.login(self.smtp_user, self.smtp_pass)
            client.send_message(message)
        return True
