#!/usr/bin/env python3
"""One-time OAuth authorization helper for each freee account.

Usage:
  python3 freee_auth.py personal     # prints the authorize URL
  python3 freee_auth.py personal CODE  # exchanges the code, saves tokens.json

The redirect URI must match the one registered in the freee app
(default: http://localhost:8080/callback). After authorizing in the
browser you are redirected to that URI with ?code=... in the address
bar; copy the code value and pass it as CODE.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    env_file = BASE / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


_load_dotenv()
TOKENS_FILE = BASE / "tokens.json"
AUTH_URL = "https://accounts.secure.freee.co.jp/public_api/authorize"
TOKEN_URL = "https://accounts.secure.freee.co.jp/public_api/token"
REDIRECT_URI = os.environ.get("FREEE_REDIRECT_URI", "http://localhost:8080/callback")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("personal", "corporate"):
        print(__doc__)
        return
    account = sys.argv[1]
    client_id = os.environ["FREEE_CLIENT_ID"]
    client_secret = os.environ["FREEE_CLIENT_SECRET"]

    if len(sys.argv) == 2:
        qs = urllib.parse.urlencode({
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
        })
        print(f"Open this URL while logged in to the '{account}' freee account:")
        print(f"{AUTH_URL}?{qs}")
        return

    code = sys.argv[2]
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code",
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "redirect_uri": REDIRECT_URI,
    }).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read())
    tokens = {}
    if TOKENS_FILE.exists():
        tokens = json.loads(TOKENS_FILE.read_text())
    tokens[account] = {"refresh_token": data["refresh_token"]}
    TOKENS_FILE.write_text(json.dumps(tokens, ensure_ascii=False, indent=2))
    print(f"saved refresh token for '{account}' to tokens.json")


if __name__ == "__main__":
    main()
