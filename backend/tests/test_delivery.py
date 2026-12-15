from __future__ import annotations

import threading
from pathlib import Path

from filestead_sign import delivery


def configure_mail(monkeypatch) -> None:
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_HOST", "mail.test")
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_PORT", "1025")
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_FROM", "filestead_sign@test.invalid")
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_SECURITY", "none")
    monkeypatch.setenv("FILESTEAD_SIGN_PUBLIC_BASE_URL", "https://cloud.example.test")


def test_mail_config_fails_closed(monkeypatch):
    monkeypatch.delenv("FILESTEAD_SIGN_SMTP_HOST", raising=False)
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_FROM", "filestead_sign@test.invalid")
    monkeypatch.setenv("FILESTEAD_SIGN_PUBLIC_BASE_URL", "https://cloud.example.test")
    assert delivery.SMTPConfig.from_env() is None

    configure_mail(monkeypatch)
    monkeypatch.setenv("FILESTEAD_SIGN_PUBLIC_BASE_URL", "javascript:alert(1)")
    assert delivery.SMTPConfig.from_env() is None

    configure_mail(monkeypatch)
    monkeypatch.setenv(
        "FILESTEAD_SIGN_PUBLIC_BASE_URL",
        "https://cloud.example.test/index.php/apps/app_api/proxy/filestead_sign",
    )
    assert delivery.SMTPConfig.from_env() is None

    configure_mail(monkeypatch)
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_FROM", "bad\r\nBcc: attacker@example.test")
    assert delivery.SMTPConfig.from_env() is None


def test_mail_config_rejects_malformed_public_origins(monkeypatch):
    for public_url in (
        "https://[",
        "https://cloud.example.test:invalid",
        "https://cloud.example.test:0",
        "https://cloud.example.test:99999",
        "https://cloud.example.test\\wrong-host",
    ):
        configure_mail(monkeypatch)
        monkeypatch.setenv("FILESTEAD_SIGN_PUBLIC_BASE_URL", public_url)
        assert delivery.SMTPConfig.from_env() is None


def test_mailboxes_with_unsafe_or_multiple_recipient_syntax_are_rejected(monkeypatch):
    configure_mail(monkeypatch)
    assert delivery.valid_mailbox("person@example.test")
    for invalid in (
        "person @example.test",
        "person\t@example.test",
        "person@example.test,local-recipient",
        "local-recipient,person@example.test",
        "Person <person@example.test>",
        "person@example.test (comment)",
    ):
        assert not delivery.valid_mailbox(invalid)
        assert delivery.send_text_email(invalid, "Subject", "Body") == "disabled"

    monkeypatch.setenv(
        "FILESTEAD_SIGN_SMTP_FROM", "filestead_sign@test.invalid,local-recipient"
    )
    assert delivery.SMTPConfig.from_env() is None


def test_plain_smtp_delivery_and_subject_sanitizing(monkeypatch):
    configure_mail(monkeypatch)
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("mail.test", 1025, 10.0)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def send_message(self, message):
            sent.append(message)

    monkeypatch.setattr(delivery.smtplib, "SMTP", FakeSMTP)
    status = delivery.send_text_email(
        "person@example.test",
        "Hallo\r\nBcc: attacker@example.test",
        "Body",
    )
    assert status == "sent"
    assert len(sent) == 1
    assert "\n" not in str(sent[0]["Subject"])
    assert sent[0]["To"] == "person@example.test"


def test_otp_secret_and_hash_are_stable_and_context_bound(tmp_path):
    secret = delivery.ensure_otp_secret(tmp_path)
    assert len(secret) == 32
    assert delivery.ensure_otp_secret(tmp_path) == secret
    first = delivery.hash_verification_code(
        secret, signer_id=7, token_hash="token-a", code="123456"
    )
    assert first == delivery.hash_verification_code(
        secret, signer_id=7, token_hash="token-a", code="123456"
    )
    assert first != delivery.hash_verification_code(
        secret, signer_id=8, token_hash="token-a", code="123456"
    )
    assert first != delivery.hash_verification_code(
        secret, signer_id=7, token_hash="token-b", code="123456"
    )


def test_parallel_first_otp_secret_call_waits_for_complete_publication(
    tmp_path, monkeypatch
):
    target = tmp_path / "otp-secret"
    file_created = threading.Event()
    continue_write = threading.Event()
    second_finished = threading.Event()
    real_open = Path.open
    results = []
    errors = []

    class PausedWriter:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            self.handle.__enter__()
            return self

        def write(self, data):
            file_created.set()
            continue_write.wait(timeout=5)
            return self.handle.write(data)

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

    def paused_open(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        if path == target and mode == "xb":
            return PausedWriter(handle)
        return handle

    def worker(done=None):
        try:
            results.append(delivery.ensure_otp_secret(tmp_path))
        except Exception as exc:  # noqa: BLE001 - assertions inspect thread errors
            errors.append(exc)
        finally:
            if done:
                done.set()

    monkeypatch.setattr(Path, "open", paused_open)
    first = threading.Thread(target=worker)
    second = threading.Thread(target=worker, args=(second_finished,))
    first.start()
    try:
        assert file_created.wait(timeout=5)
        second.start()
        assert not second_finished.wait(timeout=0.2)
    finally:
        continue_write.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert not first.is_alive() and not second.is_alive()
    assert errors == []
    assert len(results) == 2
    assert results[0] == results[1]


def test_message_links_are_absolute_and_origin_scoped(monkeypatch):
    configure_mail(monkeypatch)
    message = delivery.invitation_message(
        recipient_name="Erika",
        owner="admin",
        title="Vertrag",
        signing_path="/index.php/apps/app_api/proxy/filestead_sign/s/token",
        reminder=False,
    )
    assert message is not None
    assert (
        "https://cloud.example.test/index.php/apps/app_api/proxy/filestead_sign/s/token"
        in message[1]
    )
