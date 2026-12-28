"""GitHub App authentication helpers: webhook HMAC verification, RS256 JWT, installation tokens."""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from pathlib import Path

import httpx
import jwt


def verify_webhook_signature(
    payload_body: bytes,
    signature_header: str | None,
    webhook_secret: str,
) -> bool:
    """Verify GitHub's `X-Hub-Signature-256` header in constant time."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        webhook_secret.encode("utf-8"),
        payload_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def load_private_key_pem() -> str:
    """Load the GitHub App PEM private key from GITHUB_PRIVATE_KEY or GITHUB_PRIVATE_KEY_PATH."""
    inline = os.getenv("GITHUB_PRIVATE_KEY")
    if inline:
        # Handle single-line env vars where newlines are escaped as literal `\n`.
        return inline.replace("\\n", "\n")

    key_path = os.getenv("GITHUB_PRIVATE_KEY_PATH")
    if key_path:
        path = Path(key_path)
        if not path.is_file():
            raise FileNotFoundError(f"GITHUB_PRIVATE_KEY_PATH does not exist: {path}")
        return path.read_text(encoding="utf-8")

    raise ValueError(
        "GitHub App private key missing. Set GITHUB_PRIVATE_KEY or GITHUB_PRIVATE_KEY_PATH."
    )


def generate_app_jwt(
    app_id: str | int | None = None,
    private_key_pem: str | None = None,
) -> str:
    """Mint a short-lived RS256 JWT for authenticating as the GitHub App."""
    resolved_app_id = str(app_id or os.getenv("GITHUB_APP_ID") or "").strip()
    if not resolved_app_id:
        raise ValueError("GITHUB_APP_ID is required to generate a GitHub App JWT.")
    pem = private_key_pem or load_private_key_pem()

    now = int(time.time())
    payload = {
        "iat": now - 60,  # allow 60s clock drift
        "exp": now + 540,  # 9 minutes (GitHub max is 10 minutes)
        "iss": resolved_app_id,
    }
    token = jwt.encode(payload, pem, algorithm="RS256")
    return token if isinstance(token, str) else token.decode("utf-8")


def get_installation_token(
    installation_id: int,
    *,
    app_id: str | int | None = None,
    private_key_pem: str | None = None,
    api_base: str = "https://api.github.com",
) -> str:
    """Exchange a GitHub App JWT for a 1-hour installation access token."""
    app_jwt = generate_app_jwt(app_id=app_id, private_key_pem=private_key_pem)
    url = f"{api_base.rstrip('/')}/app/installations/{installation_id}/access_tokens"
    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    with httpx.Client(timeout=20.0) as client:
        resp = client.post(url, headers=headers)
        resp.raise_for_status()
        return str(resp.json()["token"])
