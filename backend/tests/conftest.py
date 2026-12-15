"""Shared fixtures for the FastAPI route tests.

The routes are exercised in-process with FastAPI's TestClient: a real
temp-file SQLite database and the real signing core, but Nextcloud (files,
notifications, acting user) is replaced by an in-memory fake. That covers
the route logic - auth, state guards, wiring - without a running container.
The end-to-end path through a real deployment is a manual walkthrough, see
docs/INSTALL.md section 5.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nc_py_api.ex_app import nc_app

from filestead_sign import db
from filestead_sign.api import router as api_router
from filestead_sign.api.public import PublicResponseHeadersMiddleware
from filestead_sign.api.public import router as public_router
from filestead_sign.middleware import RequestBodyLimitMiddleware


class _FakeFiles:
    """Shared in-memory file store standing in for the owner's NC files."""

    _store: dict[str, bytes] = {}

    def makedirs(self, path: str, exist_ok: bool = False) -> None:  # noqa: D401
        pass

    def upload(self, path: str, data: bytes) -> None:
        _FakeFiles._store[path] = bytes(data)

    def download(self, path: str) -> bytes:
        if path not in _FakeFiles._store:
            raise FileNotFoundError(path)
        return _FakeFiles._store[path]

    def delete(self, path: str) -> None:
        if path not in _FakeFiles._store:
            raise FileNotFoundError(path)
        del _FakeFiles._store[path]


class _FakeNotifications:
    _log: list[tuple[str, str]] = []

    def create(self, subject: str, message: str) -> None:
        _FakeNotifications._log.append((subject, message))


class FakeNextcloud:
    """Minimal stand-in for nc_py_api's NextcloudApp used by the routes.

    Files and notifications share class-level state so that every instance
    (the injected acting user AND the ones _owner_files/_notify create)
    talks to the same store, mirroring one Nextcloud instance.
    """

    def __init__(self, *args, **kwargs) -> None:
        self._user = ""
        self.files = _FakeFiles()
        self.notifications = _FakeNotifications()

    @property
    def user(self) -> str:
        return self._user

    def set_user(self, uid: str) -> None:
        self._user = uid

    def log(self, *args, **kwargs) -> None:
        pass

    @classmethod
    def reset(cls) -> None:
        _FakeFiles._store.clear()
        _FakeNotifications._log.clear()


@pytest.fixture(scope="session")
def _base_dir(tmp_path_factory):
    """One data dir per session so the app CA is generated only once."""
    from filestead_sign.core import ca

    base = tmp_path_factory.mktemp("apidata")
    ca.ensure_signing_material(base / "ca")
    return base


@pytest.fixture
def api(_base_dir, monkeypatch):
    # Fresh database per test (keep the session CA next to it).
    for stale in _base_dir.glob("filestead_sign.db*"):
        stale.unlink()
    db_path = _base_dir / "filestead_sign.db"
    conn = db.connect(db_path)
    db.migrate(conn)
    conn.close()

    monkeypatch.setattr("filestead_sign.api.NextcloudApp", FakeNextcloud)
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_HOST", "mail.test")
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_PORT", "1025")
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_FROM", "filestead_sign@test.invalid")
    monkeypatch.setenv("FILESTEAD_SIGN_SMTP_SECURITY", "none")
    monkeypatch.setenv("FILESTEAD_SIGN_PUBLIC_BASE_URL", "http://testserver")
    mailbox: list[tuple[str, str, str]] = []

    def fake_send_text_email(to: str, subject: str, body: str) -> str:
        mailbox.append((to, subject, body))
        return "sent"

    monkeypatch.setattr("filestead_sign.delivery.send_text_email", fake_send_text_email)
    FakeNextcloud.reset()

    from filestead_sign.api import public as pub

    pub._BUCKETS.clear()
    pub._GLOBAL.clear()

    app = FastAPI()
    app.add_middleware(
        RequestBodyLimitMiddleware,
        max_bytes=4 * 1024 * 1024,
        upload_max_bytes=51 * 1024 * 1024,
        public_json_max_bytes=64 * 1024,
        json_max_bytes=1024 * 1024,
    )
    app.add_middleware(PublicResponseHeadersMiddleware)
    app.include_router(api_router)
    app.include_router(public_router)
    app.state.db_path = db_path

    state = {"user": "admin"}

    def fake_nc_app() -> FakeNextcloud:
        nc = FakeNextcloud()
        nc.set_user(state["user"])
        return nc

    app.dependency_overrides[nc_app] = fake_nc_app

    client = TestClient(app)
    return SimpleNamespace(
        client=client,
        state=state,
        files=_FakeFiles._store,
        notifications=_FakeNotifications._log,
        mailbox=mailbox,
        db_path=db_path,
    )
