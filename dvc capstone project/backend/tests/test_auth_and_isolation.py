import time

import jwt
import pytest
from fastapi import HTTPException

from app import auth, main, versioning


def _hs256_token(payload, secret="test-secret"):
    return jwt.encode(payload, secret, algorithm="HS256")


def test_auth_rejects_request_without_bearer_header():
    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user_id(None)

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Missing or invalid Authorization header"


def test_auth_rejects_malformed_token():
    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user_id("Bearer not-a-jwt")

    assert exc_info.value.status_code == 401
    assert "Malformed token" in exc_info.value.detail


def test_auth_accepts_valid_hs256_token(monkeypatch):
    monkeypatch.setattr(auth, "SUPABASE_JWT_SECRET", "test-secret")

    token = _hs256_token(
        {
            "sub": "user-a",
            "aud": "authenticated",
            "exp": int(time.time()) + 300,
        }
    )

    assert auth.get_current_user_id(f"Bearer {token}") == "user-a"


def test_auth_rejects_hs256_token_with_wrong_secret(monkeypatch):
    monkeypatch.setattr(auth, "SUPABASE_JWT_SECRET", "test-secret")

    token = _hs256_token(
        {
            "sub": "user-a",
            "aud": "authenticated",
            "exp": int(time.time()) + 300,
        },
        secret="wrong-secret",
    )

    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user_id(f"Bearer {token}")

    assert exc_info.value.status_code == 401
    assert "Invalid or expired token" in exc_info.value.detail


def test_auth_rejects_expired_hs256_token(monkeypatch):
    monkeypatch.setattr(auth, "SUPABASE_JWT_SECRET", "test-secret")

    token = _hs256_token(
        {
            "sub": "user-a",
            "aud": "authenticated",
            "exp": int(time.time()) - 1,
        }
    )

    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user_id(f"Bearer {token}")

    assert exc_info.value.status_code == 401
    assert "Invalid or expired token" in exc_info.value.detail


def test_auth_rejects_token_without_valid_subject_claim(monkeypatch):
    monkeypatch.setattr(auth, "SUPABASE_JWT_SECRET", "test-secret")

    token = _hs256_token(
        {
            "aud": "authenticated",
            "exp": int(time.time()) + 300,
        }
    )

    with pytest.raises(HTTPException) as exc_info:
        auth.get_current_user_id(f"Bearer {token}")

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Token is missing a valid user id claim"


def test_user_b_cannot_list_user_a_project_versions(tmp_path, monkeypatch):
    monkeypatch.setattr(versioning, "USERS_DIR", tmp_path / "users")

    user_a = "user-a"
    user_b = "user-b"
    project = versioning.create_project(user_a, "Private Project")

    versioning.save_version(
        user_a,
        project["id"],
        {"secret.txt": b"user a private data"},
        "Private version",
    )

    with pytest.raises(HTTPException) as exc_info:
        main.get_versions(project["id"], user_id=user_b)

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Project not found"


def test_user_b_cannot_read_user_a_version_detail(tmp_path, monkeypatch):
    monkeypatch.setattr(versioning, "USERS_DIR", tmp_path / "users")

    user_a = "user-a"
    user_b = "user-b"
    project = versioning.create_project(user_a, "Private Project")

    versioning.save_version(
        user_a,
        project["id"],
        {"secret.txt": b"user a private data"},
        "Private version",
    )

    with pytest.raises(HTTPException) as exc_info:
        main.get_version_detail(project["id"], 1, user_id=user_b)

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Version not found"