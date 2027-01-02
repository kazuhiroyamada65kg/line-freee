#!/usr/bin/env python3
"""Persistent freee token storage.

Render's free web-service filesystem is ephemeral: tokens.json disappears
on restart/redeploy, while freee rotates the refresh token on every
refresh. The rotated token was therefore lost and the stale token in
FREEE_TOKENS_JSON failed with invalid_grant, forcing re-authorization.

Storage priority (first configured wins for writes; reads merge
env < file < remote so the newest remote copy always wins):
  1. Upstash Redis REST  (UPSTASH_REDIS_REST_URL + UPSTASH_REDIS_REST_TOKEN)
  2. Render API env sync (RENDER_API_KEY + RENDER_SERVICE_ID):
     writes FREEE_TOKENS_JSON back to the service env. This triggers a
     redeploy, so it is a fallback, not the preferred store.
  3. Local file only (not persistent on Render free tier).
"""
import json
import os
import urllib.request
import urllib.error
from pathlib import Path

KEY = os.environ.get("FREEE_TOKENS_KEY", "line-freee:tokens")


def _upstash(cmd):
    url = os.environ.get("UPSTASH_REDIS_REST_URL", "").rstrip("/")
    token = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "")
    if not url or not token:
        return None
    req = urllib.request.Request(
        url, data=json.dumps(cmd).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read()).get("result")


def _render_sync(tokens: dict) -> bool:
    api_key = os.environ.get("RENDER_API_KEY", "")
    service_id = os.environ.get("RENDER_SERVICE_ID", "")
    if not api_key or not service_id:
        return False
    req = urllib.request.Request(
        f"https://api.render.com/v1/services/{service_id}/env-vars/"
        "FREEE_TOKENS_JSON",
        data=json.dumps({"value": json.dumps(tokens)}).encode(),
        method="PUT",
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status in (200, 201)


def persistence_mode() -> str:
    if os.environ.get("UPSTASH_REDIS_REST_URL") and \
            os.environ.get("UPSTASH_REDIS_REST_TOKEN"):
        return "upstash"
    if os.environ.get("RENDER_API_KEY") and \
            os.environ.get("RENDER_SERVICE_ID"):
        return "render-env"
    return "file-only (NOT persistent on Render free tier)"


def load_tokens(tokens_file: Path) -> dict:
    merged = {}
    raw = os.environ.get("FREEE_TOKENS_JSON", "")
    if raw:
        try:
            merged.update(json.loads(raw))
        except json.JSONDecodeError:
            pass
    if tokens_file.exists():
        try:
            merged.update(json.loads(tokens_file.read_text()))
        except (json.JSONDecodeError, OSError):
            pass
    try:
        remote = _upstash(["GET", KEY])
        if remote:
            merged.update(json.loads(remote))
    except Exception:  # noqa: BLE001 - fall back to env/file copy
        pass
    return merged


def save_tokens(tokens: dict, tokens_file: Path) -> str:
    """Persist tokens; returns the store used. Never logs token values."""
    tokens_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = tokens_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(tokens, ensure_ascii=False, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(tokens_file)
    try:
        if _upstash(["SET", KEY, json.dumps(tokens)]) is not None:
            return "upstash"
    except Exception:  # noqa: BLE001
        pass
    try:
        if _render_sync(tokens):
            return "render-env"
    except Exception:  # noqa: BLE001
        pass
    return "file-only"
