from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.library import photo_owner_dir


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
