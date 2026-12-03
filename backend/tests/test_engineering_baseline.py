from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app.db import connect
from app.library import photo_owner_dir
from app.main import app
from conftest import import_txt


def test_api_responses_include_basic_security_headers(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "same-origin"
    # API JSON 不需要页面 CSP，避免影响现有 API 客户端。
    assert "Content-Security-Policy" not in response.headers


def test_non_api_responses_include_csp(client):
    response = client.get("/frontend-placeholder")
    assert response.headers["Content-Security-Policy"].startswith("default-src 'self'")
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_photo_owner_dir_isolates_real_accounts(tmp_path):
    settings = SimpleNamespace(photo_dir=tmp_path)
    assert photo_owner_dir(settings, "user-a") == tmp_path / "user-a"
    assert photo_owner_dir(settings, "user-b") == tmp_path / "user-b"
    assert photo_owner_dir(settings, "u_local") == tmp_path / "u_local"


@pytest.mark.parametrize("owner_id", ["../other", "a/b", "", "bad id", "x" * 81])
def test_photo_owner_dir_rejects_unsafe_owner(tmp_path, owner_id):
    settings = SimpleNamespace(photo_dir=tmp_path)
    with pytest.raises(HTTPException) as exc_info:
        photo_owner_dir(settings, owner_id)
    assert exc_info.value.status_code == 400


def _jpeg_bytes() -> bytes:
    image = Image.new("RGB", (200, 200), "#f8f3e8")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def test_context_photo_file_is_confined_to_photo_dir(client):
    """库内 local_path 被篡改指向照片根目录之外时，文件接口必须拒绝返回。"""
    book = import_txt(client, "# 第一章 开始\n零段。\n\n一段。", filename="ctx.txt", title="情境书")
    items = client.get(f"/api/books/{book['id']}/passages").json()["items"]
    payload = {
        "started_at": "2026-10-25T10:00:00+08:00",
        "ended_at": "2026-10-25T03:00:00+00:00",
        "timezone": "Asia/Shanghai",
        "start_anchor": items[0]["id"],
        "current_anchor": items[0]["id"],
        "session_type": "reread",
        "sequential_confirmed": False,
        "anchor_read_confirmed": True,
        "client_request_id": "ctx-photo-guard",
    }
    session = client.post(f"/api/books/{book['id']}/sessions", json=payload)
    assert session.status_code == 201, session.text
    session_id = session.json()["id"]

    attach = client.post(
        f"/api/reading-sessions/{session_id}/context-photos",
        files={"file": ("ctx.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    assert attach.status_code == 201, attach.text
    photo_id = attach.json()["id"]

    file_url = f"/api/reading-sessions/{session_id}/context-photos/{photo_id}/file"
    assert client.get(file_url).status_code == 200

    settings = client.app.state.settings
    outside = settings.data_dir / "escaped.jpg"
    outside.write_bytes(_jpeg_bytes())
    conn = connect(settings)
    try:
        conn.execute("UPDATE reading_context_photos SET local_path = ? WHERE id = ?", (str(outside), photo_id))
        conn.commit()
    finally:
        conn.close()
    assert client.get(file_url).status_code == 404


@pytest.fixture
def auth_client(tmp_path, monkeypatch):
    monkeypatch.setenv("YUEJI_DATA_DIR", str(tmp_path / "auth-data"))
    monkeypatch.setenv("YUEJI_SEED_SAMPLES", "false")
    monkeypatch.setenv("YUEJI_AUTH_REQUIRED", "true")
    monkeypatch.setenv("YUEJI_TEST_INVITE_CODE", "E2E-INVITE-2026")
    with TestClient(app) as test_client:
        yield test_client


def test_failed_register_removes_prepared_user_database(auth_client):
    """邀请码校验失败时，预先准备的孤儿用户库必须被清理，且不影响已注册用户的库。"""
    settings = auth_client.app.state.settings
    bad = auth_client.post(
        "/api/auth/register",
        json={"invite_code": "WRONG-CODE", "username": "孤儿", "password": "TrialPassword-2026"},
    )
    assert bad.status_code == 403
    assert list(settings.user_databases_dir.glob("*.sqlite3")) == []

    ok = auth_client.post(
        "/api/auth/register",
        json={"invite_code": "E2E-INVITE-2026", "username": "正常", "password": "TrialPassword-2026"},
    )
    assert ok.status_code == 201, ok.text
    kept = list(settings.user_databases_dir.glob("*.sqlite3"))
    assert len(kept) == 1

    bad_again = auth_client.post(
        "/api/auth/register",
        json={"invite_code": "WRONG-CODE", "username": "再试", "password": "TrialPassword-2026"},
    )
    assert bad_again.status_code == 403
    assert list(settings.user_databases_dir.glob("*.sqlite3")) == kept


def test_ai_connection_endpoints_are_rate_limited(client):
    """创建与检测连接都会触发真实外部调用，必须与其他敏感端点一样限流。"""
    payload = {"alias": "限流", "provider_type": "mock", "model_id": "mock-reader-v1", "base_url": "mock://local", "scenario": "success"}
    first = client.post("/api/ai/connections", json=payload)
    assert first.status_code == 201, first.text
    connection_id = first.json()["id"]

    creates = [client.post("/api/ai/connections", json={**payload, "alias": f"限流{i}"}).status_code for i in range(10)]
    assert set(creates[:-1]) == {201}
    assert creates[-1] == 429

    verifies = [client.post(f"/api/ai/connections/{connection_id}/verify").status_code for _ in range(11)]
    assert verifies[0] == 200
    assert verifies[-1] == 429
