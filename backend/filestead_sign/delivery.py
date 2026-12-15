"""Privacy-conscious SMTP delivery and external email verification helpers."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import smtplib
import ssl
import threading
from dataclasses import dataclass
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit


_OTP_SECRET_LOCK = threading.Lock()


def valid_mailbox(value: str) -> bool:
    """Accept one plain mailbox without display names or unsafe whitespace."""
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127
        for character in value
    ):
        return False
    try:
        mailbox = Address(addr_spec=value)
    except (ValueError, HeaderParseError):
        return False
    return bool(mailbox.username and mailbox.domain and mailbox.addr_spec == value)


def _subject(value: str) -> str:
    return " ".join(value.replace("\r", " ").replace("\n", " ").split())


@dataclass(frozen=True)
class SMTPConfig:
    host: str
    port: int
    sender: str
    security: str
    username: str | None
    password: str | None
    public_base_url: str
    timeout: float = 10.0

    @classmethod
    def from_env(cls) -> SMTPConfig | None:
        host = os.environ.get("FILESTEAD_SIGN_SMTP_HOST", "").strip()
        sender = os.environ.get("FILESTEAD_SIGN_SMTP_FROM", "").strip()
        public_base_url = os.environ.get("FILESTEAD_SIGN_PUBLIC_BASE_URL", "").strip().rstrip("/")
        if not host or not sender or not valid_mailbox(sender) or not public_base_url:
            return None
        try:
            parsed = urlsplit(public_base_url)
            hostname = parsed.hostname
            url_port = parsed.port
        except ValueError:
            return None
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or not hostname
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
            or url_port == 0
            or "\\" in parsed.netloc
            or any(
                character.isspace() or ord(character) < 32 or ord(character) == 127
                for character in public_base_url
            )
        ):
            return None
        security = os.environ.get("FILESTEAD_SIGN_SMTP_SECURITY", "starttls").strip().lower()
        if security not in {"none", "starttls", "ssl"}:
            return None
        try:
            port = int(
                os.environ.get(
                    "FILESTEAD_SIGN_SMTP_PORT",
                    "465" if security == "ssl" else "25",
                )
            )
            timeout = float(os.environ.get("FILESTEAD_SIGN_SMTP_TIMEOUT", "10"))
        except ValueError:
            return None
        if not (1 <= port <= 65535) or not (1 <= timeout <= 30):
            return None
        username = os.environ.get("FILESTEAD_SIGN_SMTP_USERNAME") or None
        password = os.environ.get("FILESTEAD_SIGN_SMTP_PASSWORD") or None
        if bool(username) != bool(password):
            return None
        return cls(
            host=host,
            port=port,
            sender=sender,
            security=security,
            username=username,
            password=password,
            public_base_url=public_base_url,
            timeout=timeout,
        )


def absolute_url(path: str, config: SMTPConfig) -> str:
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("public path must be origin-relative")
    return f"{config.public_base_url}{path}"


def send_text_email(to: str, subject: str, body: str) -> str:
    """Send one plain-text message and return a stable delivery status.

    Exceptions and SMTP response text may contain deployment details, so
    callers receive only ``sent``, ``disabled`` or ``failed``.
    """
    config = SMTPConfig.from_env()
    if config is None or not valid_mailbox(to):
        return "disabled"
    message = EmailMessage()
    message["From"] = config.sender
    message["To"] = to
    message["Subject"] = _subject(subject)
    message.set_content(body)
    try:
        if config.security == "ssl":
            client = smtplib.SMTP_SSL(
                config.host,
                config.port,
                timeout=config.timeout,
                context=ssl.create_default_context(),
            )
        else:
            client = smtplib.SMTP(config.host, config.port, timeout=config.timeout)
        with client:
            if config.security == "starttls":
                client.starttls(context=ssl.create_default_context())
            if config.username and config.password:
                client.login(config.username, config.password)
            client.send_message(message)
    except (OSError, smtplib.SMTPException):
        return "failed"
    return "sent"


def invitation_message(
    *, recipient_name: str, owner: str, title: str, signing_path: str, reminder: bool
) -> tuple[str, str] | None:
    config = SMTPConfig.from_env()
    if config is None:
        return None
    link = absolute_url(signing_path, config)
    subject = (
        f"Erinnerung: Unterschrift für „{title}“"
        if reminder
        else f"Unterschrift angefragt: „{title}“"
    )
    lead = "Dies ist eine Erinnerung." if reminder else "Eine Unterschrift wurde angefragt."
    body = (
        f"Hallo {recipient_name},\n\n"
        f"{lead}\n"
        f"Absender: {owner}\n"
        f"Dokument: {title}\n\n"
        f"Sicher öffnen und prüfen:\n{link}\n\n"
        "Vor dem Zugriff auf das Dokument wird deine E-Mail-Adresse mit einem "
        "separat angeforderten Einmalcode bestätigt. Der Link darf nicht "
        "weitergegeben werden.\n\n"
        "Filestead Sign stellt eine einfache elektronische Signatur (SES) bereit, "
        "keine qualifizierte elektronische Signatur."
    )
    return subject, body


def verification_message(*, recipient_name: str, code: str, title: str) -> tuple[str, str]:
    return (
        f"Bestätigungscode für „{title}“",
        (
            f"Hallo {recipient_name},\n\n"
            f"dein Filestead Sign-Bestätigungscode lautet:\n\n{code}\n\n"
            "Der Code ist 10 Minuten gültig. Wenn du ihn nicht angefordert hast, "
            "ignoriere diese Nachricht."
        ),
    )


def completion_message(
    *, recipient_name: str, title: str, receipt_path: str
) -> tuple[str, str] | None:
    config = SMTPConfig.from_env()
    if config is None:
        return None
    link = absolute_url(receipt_path, config)
    return (
        f"Signaturvorgang abgeschlossen: „{title}“",
        (
            f"Hallo {recipient_name},\n\n"
            f"der Signaturvorgang für „{title}“ ist abgeschlossen.\n\n"
            f"Finales Dokument und Prüfbeleg abrufen:\n{link}\n\n"
            "Der Beleglink ist zeitlich begrenzt und kann vom Absender gesperrt werden."
        ),
    )


def ensure_otp_secret(data_dir: Path) -> bytes:
    # Sync API routes share one process through a threadpool. Serialize the
    # first-use path so another request cannot observe the exclusively created
    # file in the short interval before its 32-byte secret has been written.
    with _OTP_SECRET_LOCK:
        path = data_dir / "otp-secret"
        if path.exists():
            secret = path.read_bytes()
            if len(secret) != 32:
                raise RuntimeError("invalid OTP secret")
            return secret
        data_dir.mkdir(parents=True, exist_ok=True)
        secret = secrets.token_bytes(32)
        try:
            with path.open("xb") as handle:
                handle.write(secret)
            try:
                path.chmod(0o600)
            except OSError:
                pass
            return secret
        except FileExistsError:
            secret = path.read_bytes()
            if len(secret) != 32:
                raise RuntimeError("invalid OTP secret")
            return secret


def hash_verification_code(
    secret: bytes, *, signer_id: int, token_hash: str, code: str
) -> str:
    payload = f"{signer_id}:{token_hash}:{code}".encode()
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()
