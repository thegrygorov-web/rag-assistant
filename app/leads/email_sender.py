"""Stage 8: Email format validation and pluggable email delivery providers.

Supports three providers via `.env` (`EMAIL_PROVIDER`):
- `mock`: Safe in-memory sender for local development & automated tests.
- `smtp`: Standard SMTP server using Python's built-in `smtplib`.
- `resend`: Resend HTTP API using `httpx` (already installed in requirements).
"""

from __future__ import annotations  # Дозволяє сучасно описувати типи даних у Python

import base64  # Кодує файл Lead Magnet для передачі через Resend HTTP API
import logging  # Логування відправлених листів (корисно у mock-режимі та при помилках)
import re  # Регулярний вираз для перевірки синтаксису email
import smtplib  # Вбудований у Python клієнт для надсилання пошти через SMTP
from dataclasses import dataclass, field  # Структури даних для листа та результату доставки
from email.message import EmailMessage  # Стандартний конструктор електронного листа з вкладенням
from typing import Protocol  # Описує спільний інтерфейс для всіх відправників (mock, smtp, resend)
from uuid import uuid4  # Генерує ID листа у mock-режимі

import httpx  # HTTP-клієнт для виклику API Resend без додаткових бібліотек

from app.config import Settings  # Налаштування провайдера пошти з .env

logger = logging.getLogger(__name__)

# Сувора, але практична перевірка формату email:
# - без пробілів;
# - локальна частина до `@`;
# - домен з крапкою та TLD щонайменше з 2 літер (напр. user@company.com).
_EMAIL_REGEX = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$"
)


def validate_email_address(raw_email: str) -> tuple[bool, str | None]:
    """Нормалізує та перевіряє формат email. Повертає `(is_valid, normalized_email)`."""
    if not raw_email or not isinstance(raw_email, str):
        return False, None

    cleaned = raw_email.strip().lower()
    if len(cleaned) > 254 or ".." in cleaned:
        return False, None

    if not _EMAIL_REGEX.match(cleaned):
        return False, None

    return True, cleaned


@dataclass(frozen=True)
class EmailPayload:
    """Усе необхідне для надсилання одного листа з Lead Magnet."""

    to_email: str
    subject: str
    body_text: str
    attachment_name: str
    attachment_content: bytes | str
    body_html: str | None = None

    def attachment_bytes(self) -> bytes:
        """Повертає вміст вкладення у вигляді `bytes` для будь-якого типу файлу."""
        if isinstance(self.attachment_content, bytes):
            return self.attachment_content
        return self.attachment_content.encode("utf-8")


@dataclass(frozen=True)
class EmailSendResult:
    """Результат спроби надіслати лист (окремо від збереження контакту в БД)."""

    success: bool
    provider: str
    message_id: str | None = None
    error: str | None = None


class EmailSender(Protocol):
    """Спільний контракт для всіх поштових провайдерів."""

    provider_name: str

    def send(self, payload: EmailPayload) -> EmailSendResult:
        """Надсилає лист і повертає `EmailSendResult` (не кидає необроблених винятків)."""
        ...


class MockEmailSender:
    """Безпечний локальний відправник: зберігає листи в пам'яті замість реальної пошти."""

    provider_name = "mock"

    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.sent_emails: list[EmailPayload] = []

    def send(self, payload: EmailPayload) -> EmailSendResult:
        if self.should_fail:
            return EmailSendResult(
                success=False,
                provider=self.provider_name,
                error="Simulated email provider failure.",
            )
        self.sent_emails.append(payload)
        msg_id = f"mock_{uuid4().hex[:12]}"
        logger.info(
            "MockEmailSender delivered '%s' to %s (id=%s)",
            payload.attachment_name,
            payload.to_email,
            msg_id,
        )
        return EmailSendResult(
            success=True,
            provider=self.provider_name,
            message_id=msg_id,
        )


@dataclass
class SmtpEmailSender:
    """Реальне надсилання через SMTP-сервер (наприклад, Gmail, Mailgun, SES SMTP)."""

    host: str
    port: int
    username: str
    password: str
    from_email: str
    use_tls: bool = True
    provider_name: str = field(default="smtp", init=False)

    def send(self, payload: EmailPayload) -> EmailSendResult:
        if not self.host:
            return EmailSendResult(
                success=False,
                provider=self.provider_name,
                error="SMTP_HOST is not configured.",
            )

        msg = EmailMessage()
        msg["Subject"] = payload.subject
        msg["From"] = self.from_email
        msg["To"] = payload.to_email
        msg.set_content(payload.body_text)
        if payload.body_html:
            msg.add_alternative(payload.body_html, subtype="html")

        ext = payload.attachment_name.lower().rsplit(".", 1)[-1] if "." in payload.attachment_name else ""
        if ext == "pdf":
            maintype, subtype = "application", "pdf"
        elif ext == "md":
            maintype, subtype = "text", "markdown"
        else:
            maintype, subtype = "application", "octet-stream"

        msg.add_attachment(
            payload.attachment_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=payload.attachment_name,
        )

        try:
            with smtplib.SMTP(self.host, self.port, timeout=15) as server:
                if self.use_tls:
                    server.starttls()
                if self.username and self.password:
                    server.login(self.username, self.password)
                server.send_message(msg)
            return EmailSendResult(
                success=True,
                provider=self.provider_name,
                message_id=f"smtp_{uuid4().hex[:12]}",
            )
        except Exception as exc:
            logger.warning("SMTP delivery failed: %s", exc)
            return EmailSendResult(
                success=False,
                provider=self.provider_name,
                error=str(exc),
            )


@dataclass
class ResendEmailSender:
    """Надсилання через сучасний API Resend (https://resend.com)."""

    api_key: str
    from_email: str
    provider_name: str = field(default="resend", init=False)

    def send(self, payload: EmailPayload) -> EmailSendResult:
        if not self.api_key:
            return EmailSendResult(
                success=False,
                provider=self.provider_name,
                error="RESEND_API_KEY is not configured.",
            )

        encoded_attachment = base64.b64encode(
            payload.attachment_bytes()
        ).decode("ascii")

        email_json: dict[str, object] = {
            "from": self.from_email,
            "to": [payload.to_email],
            "subject": payload.subject,
            "text": payload.body_text,
            "attachments": [
                {
                    "filename": payload.attachment_name,
                    "content": encoded_attachment,
                }
            ],
        }
        if payload.body_html:
            email_json["html"] = payload.body_html

        try:
            resp = httpx.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=email_json,
                timeout=15.0,
            )
            if resp.status_code >= 400:
                return EmailSendResult(
                    success=False,
                    provider=self.provider_name,
                    error=f"Resend API error {resp.status_code}: {resp.text[:200]}",
                )
            data = resp.json()
            return EmailSendResult(
                success=True,
                provider=self.provider_name,
                message_id=data.get("id"),
            )
        except Exception as exc:
            logger.warning("Resend delivery failed: %s", exc)
            return EmailSendResult(
                success=False,
                provider=self.provider_name,
                error=str(exc),
            )


def create_email_sender(settings: Settings) -> EmailSender:
    """Створює потрібний поштовий провайдер на основі `EMAIL_PROVIDER` з `.env`."""
    provider = (settings.email_provider or "mock").strip().lower()
    if provider == "smtp":
        return SmtpEmailSender(
            host=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_user,
            password=settings.smtp_password,
            from_email=settings.email_from,
            use_tls=settings.smtp_use_tls,
        )
    if provider == "resend":
        return ResendEmailSender(
            api_key=settings.resend_api_key,
            from_email=settings.email_from,
        )
    return MockEmailSender()
