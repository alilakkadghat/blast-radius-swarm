"""Unit tests for the GitHub App webhook server, auth helpers, and .blast-radius.yml config."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.config import build_sanitized_env, load_repo_config
from app.github_auth import (
    generate_app_jwt,
    get_installation_token,
    verify_webhook_signature,
)
from app.webhook_server import app


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_load_repo_config_and_sanitized_env(tmp_path: Path) -> None:
    cfg_file = tmp_path / ".blast-radius.yml"
    cfg_file.write_text(
        'build_command: "npm run build"\n'
        'start_command: "npm run preview -- --port 3000"\n'
        'health_url: "http://127.0.0.1:3000/health"\n'
        'app_url: "http://127.0.0.1:3000"\n',
        encoding="utf-8",
    )
    cfg = load_repo_config(tmp_path)
    assert cfg.build_command == "npm run build"
    assert cfg.start_command == "npm run preview -- --port 3000"
    assert cfg.app_url == "http://127.0.0.1:3000"
    assert cfg.provider == "gemini"

    sanitized = build_sanitized_env(
        {
            "PATH": "/usr/bin",
            "GEMINI_API_KEY": "secret-gemini",
            "GITHUB_PRIVATE_KEY": "secret-pem",
            "GITHUB_WEBHOOK_SECRET": "secret-hook",
            "NODE_ENV": "production",
        }
    )
    assert sanitized == {"PATH": "/usr/bin", "NODE_ENV": "production"}


def test_load_repo_config_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"\.blast-radius\.yml"):
        load_repo_config(tmp_path)


def test_jwt_generation_and_installation_token_exchange() -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")

    token_jwt = generate_app_jwt(app_id="98765", private_key_pem=pem)
    assert token_jwt.count(".") == 2

    with patch("httpx.Client") as mock_client_cls:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"token": "ghs_ephemeral_install_token"}
        client = mock_client_cls.return_value.__enter__.return_value
        client.post.return_value = mock_resp

        inst_token = get_installation_token(
            installation_id=555111,
            app_id="98765",
            private_key_pem=pem,
        )
        assert inst_token == "ghs_ephemeral_install_token"
        called_url = client.post.call_args.args[0]
        assert called_url.endswith("/app/installations/555111/access_tokens")


def test_webhook_rejects_invalid_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "super-secret")
    client = TestClient(app)

    resp = client.post(
        "/webhook",
        content=b'{"zen": "hi"}',
        headers={
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": "sha256=deadbeef",
        },
    )
    assert resp.status_code == 401


def test_webhook_ping_and_pr_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "test-webhook-secret"
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", secret)
    client = TestClient(app)

    # 1. Ping event
    ping_body = json.dumps({"zen": "Keep it logically awesome."}).encode("utf-8")
    ping_resp = client.post(
        "/webhook",
        content=ping_body,
        headers={
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": _sign(ping_body, secret),
        },
    )
    assert ping_resp.status_code == 202
    assert ping_resp.json() == {"status": "pong"}

    # 2. pull_request opened dispatches background verification job
    pr_payload = {
        "action": "opened",
        "installation": {"id": 424242},
        "repository": {
            "full_name": "alilakkadghat/other-app",
            "clone_url": "https://github.com/alilakkadghat/other-app.git",
        },
        "pull_request": {
            "number": 7,
            "base": {"ref": "main"},
            "head": {"sha": "abc123def4567890"},
        },
    }
    pr_body = json.dumps(pr_payload).encode("utf-8")

    with patch("app.webhook_server.verify_pull_request") as mock_verify:
        resp = client.post(
            "/webhook",
            content=pr_body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-Hub-Signature-256": _sign(pr_body, secret),
            },
        )
        assert resp.status_code == 202
        assert resp.json() == {
            "status": "accepted",
            "repository": "alilakkadghat/other-app",
            "pr_number": 7,
        }
        mock_verify.assert_called_once()
        job = mock_verify.call_args.args[0]
        assert job.installation_id == 424242
        assert job.repository == "alilakkadghat/other-app"
        assert job.pr_number == 7
        assert job.base_ref == "main"
        assert job.head_sha == "abc123def4567890"


def test_webhook_ignores_closed_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "test-webhook-secret"
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", secret)
    client = TestClient(app)

    body = json.dumps({"action": "closed"}).encode("utf-8")
    with patch("app.webhook_server.verify_pull_request") as mock_verify:
        resp = client.post(
            "/webhook",
            content=body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-Hub-Signature-256": _sign(body, secret),
            },
        )
        assert resp.status_code == 202
        assert resp.json() == {"status": "ignored", "action": "closed"}
        mock_verify.assert_not_called()


def test_verify_webhook_signature_helper() -> None:
    body = b"payload"
    sig = _sign(body, "abc")
    assert verify_webhook_signature(body, sig, "abc") is True
    assert verify_webhook_signature(body, sig, "wrong") is False
    assert verify_webhook_signature(body, None, "abc") is False


def test_load_repo_config_with_auth_and_safe_env_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_LOGIN_PASS", "seed-pass-123")
    monkeypatch.setenv("GEMINI_API_KEY", "should-never-expand")

    cfg_file = tmp_path / ".blast-radius.yml"
    cfg_file.write_text(
        'start_command: "npm run dev"\n'
        "auth:\n"
        '  login_api_url: "/api/auth/login"\n'
        "  login_body:\n"
        '    email: "supervisor@setu.test"\n'
        '    password: "${TEST_LOGIN_PASS}"\n'
        '    leaked: "${GEMINI_API_KEY}"\n'
        '  login_url: "/supervisor"\n'
        "  steps:\n"
        '    - { action: "fill", selector: "input[type=password]", value: "${TEST_LOGIN_PASS}" }\n'
        '    - { action: "click", selector: "button[type=submit]" }\n'
        '    - { action: "wait_for_network_idle" }\n',
        encoding="utf-8",
    )
    cfg = load_repo_config(tmp_path)
    assert cfg.auth is not None
    assert cfg.auth.login_api_url == "/api/auth/login"
    assert cfg.auth.login_body["password"] == "seed-pass-123"
    # Orchestrator secrets must never expand into untrusted repo config
    assert cfg.auth.login_body["leaked"] == "${GEMINI_API_KEY}"
    assert len(cfg.auth.steps) == 3
    assert cfg.auth.steps[0].value == "seed-pass-123"
