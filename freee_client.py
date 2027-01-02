#!/usr/bin/env python3
"""Minimal freee Accounting API client (stdlib only).

- Refreshes the OAuth access token from the stored refresh token and
  persists the rotated refresh token back to tokens.json.
- register_expense(): uploads the receipt image to the file box
  (POST /api/1/receipts), then creates an expense deal
  (POST /api/1/deals) with the receipt attached.
"""
import json
import mimetypes
import os
import urllib.parse
import urllib.request
import urllib.error
import uuid
import time
from pathlib import Path

API = "https://api.freee.co.jp"
TOKEN_URL = "https://accounts.secure.freee.co.jp/public_api/token"
DEFAULT_ACCOUNT_NAME = os.environ.get("FREEE_DEFAULT_ACCOUNT_NAME", "消耗品費")


class FreeeError(Exception):
    pass


class FreeeClient:
    def __init__(self, client_id, client_secret, refresh_token,
                 company_id=None, tokens_file=None, account_key=None,
                 access_token=None, expires_at=0, persist_callback=None):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.company_id = company_id
        self.tokens_file = Path(tokens_file) if tokens_file else None
        self.account_key = account_key
        self.access_token = access_token
        self.expires_at = expires_at or 0
        self.persist_callback = persist_callback

    # ---------- auth ----------
    def _refresh(self):
        if self.access_token and self.expires_at > time.time() + 300:
            return
        body = urllib.parse.urlencode({
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": self.refresh_token,
            "redirect_uri": os.environ.get(
                "FREEE_REDIRECT_URI", "http://localhost:8080/callback"),
        }).encode()
        req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise FreeeError(f"token refresh failed: {e.code} {e.read().decode()[:300]}")
        self.access_token = data["access_token"]
        self.expires_at = time.time() + int(data.get("expires_in", 86400))
        new_refresh = data.get("refresh_token")
        if new_refresh:
            self.refresh_token = new_refresh
            self._persist_refresh_token(new_refresh)

    def _persist_refresh_token(self, new_refresh):
        if not self.account_key:
            return
        tokens = {}
        if self.tokens_file and self.tokens_file.exists():
            tokens = json.loads(self.tokens_file.read_text())
        entry = tokens.setdefault(self.account_key, {})
        entry["refresh_token"] = new_refresh
        entry["access_token"] = self.access_token
        entry["expires_at"] = self.expires_at
        if self.company_id:
            entry["company_id"] = self.company_id
        if self.persist_callback:
            self.persist_callback(tokens)
        elif self.tokens_file:
            self.tokens_file.write_text(
                json.dumps(tokens, ensure_ascii=False, indent=2))

    # ---------- http ----------
    def _call(self, method, path, params=None, payload=None):
        if not self.access_token or self.expires_at <= time.time() + 300:
            self._refresh()
        url = API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={"Authorization": f"Bearer {self.access_token}",
                     "Content-Type": "application/json",
                     "X-Api-Version": "2020-06-15"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise FreeeError(f"{method} {path}: {e.code} {e.read().decode()[:400]}")

    def _upload(self, path, image_path, company_id):
        boundary = "----freee" + uuid.uuid4().hex
        filename = Path(image_path).name
        mime = mimetypes.guess_type(filename)[0] or "image/jpeg"
        file_bytes = Path(image_path).read_bytes()
        parts = []
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f"name=\"company_id\"\r\n\r\n{company_id}\r\n".encode())
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f"name=\"receipt\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n".encode() + file_bytes + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        req = urllib.request.Request(
            API + path, data=body, method="POST",
            headers={"Authorization": f"Bearer {self.access_token}",
                     "Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise FreeeError(f"upload {path}: {e.code} {e.read().decode()[:400]}")

    # ---------- business ----------
    def resolve_company_id(self):
        if self.company_id:
            return self.company_id
        data = self._call("GET", "/api/1/companies")
        companies = data.get("companies", [])
        if not companies:
            raise FreeeError("no company found for this freee account")
        self.company_id = companies[0]["id"]
        if self.account_key and self.refresh_token:
            self._persist_refresh_token(self.refresh_token)
        return self.company_id

    def _pick_account_item(self, company_id, account_name=None):
        data = self._call("GET", "/api/1/account_items",
                          params={"company_id": company_id})
        items = data.get("account_items", [])
        for wanted in (account_name, DEFAULT_ACCOUNT_NAME):
            if not wanted:
                continue
            for it in items:
                if it.get("name") == wanted:
                    return it["id"]
        for it in items:  # fallback: any expense-ish item
            if it.get("name") in ("雑費", "支払手数料", "旅費交通費"):
                return it["id"]
        if items:
            return items[0]["id"]
        raise FreeeError("no account items found")

    def _pick_tax_code(self, company_id):
        data = self._call("GET", f"/api/1/taxes/companies/{self.company_id}",
                          params={"company_id": company_id})
        taxes = data.get("taxes", [])
        for t in taxes:
            name = t.get("name_ja") or t.get("name") or ""
            if "課税仕入" in name and "10%" in name:
                return t["code"]
        for t in taxes:
            if t.get("code") is not None:
                return t["code"]
        return None

    def _pick_walletable(self, company_id, payment_method):
        """Return (walletable_id, name) for cash/card/bank/emoney, else None.

        Env override per method: FREEE_WALLETABLE_CASH / _CARD / _BANK /
        _EMONEY set to the exact walletable name to use.
        """
        if not payment_method or payment_method == "unpaid":
            return None
        data = self._call("GET", "/api/1/walletables",
                          params={"company_id": company_id})
        walletables = data.get("walletables", [])
        override = os.environ.get(
            f"FREEE_WALLETABLE_{payment_method.upper()}", "")
        if override:
            for w in walletables:
                if w.get("name") == override:
                    return w["id"], w.get("name"), w.get("type")
        type_map = {"cash": "wallet", "card": "credit_card",
                    "bank": "bank_account"}
        if payment_method == "emoney":
            keywords = ("paypay", "suica", "pasmo", "電子マネー", "icoca",
                        "nanaco", "waon", "edy", "楽天ペイ", "d払い")
            for w in walletables:
                if w.get("type") in ("bank_account", "credit_card"):
                    continue
                if any(k in (w.get("name") or "").lower() for k in keywords):
                    return w["id"], w.get("name"), w.get("type")
            payment_method = "cash"  # fall back to cash wallet
        want = type_map.get(payment_method)
        for w in walletables:
            if w.get("type") == want:
                return w["id"], w.get("name"), w.get("type")
        return None

    def register_expense(self, info: dict, image_path: str,
                         payment_method: str = None) -> dict:
        amount = info.get("amount")
        if not amount:
            raise FreeeError("金額が読み取れなかったため、取引を登録できませんでした")
        if not self.access_token or self.expires_at <= time.time() + 300:
            self._refresh()
        company_id = self.resolve_company_id()

        receipt_id = None
        if image_path and Path(image_path).exists():
            up = self._upload("/api/1/receipts", image_path, company_id)
            receipt_id = (up.get("receipt") or {}).get("id")
        account_item_id = self._pick_account_item(
            company_id, info.get("account"))
        tax_code = self._pick_tax_code(company_id)
        detail = {
            "account_item_id": account_item_id,
            "amount": amount,
            "description": info.get("description") or "",
        }
        if tax_code is not None:
            detail["tax_code"] = tax_code
        if receipt_id:
            detail["receipt_ids"] = [receipt_id]
        payload = {
            "company_id": company_id,
            "type": "expense",
            "issue_date": info.get("date") or _today(),
            "details": [detail],
        }
        partner = info.get("partner")
        if partner:
            payload["partner_name"] = partner
        walletable = self._pick_walletable(company_id, payment_method)
        if walletable:
            payload["payments"] = [{
                "date": payload["issue_date"],
                "from_walletable_id": walletable[0],
                "from_walletable_type": walletable[2],
                "amount": amount,
            }]
        data = self._call("POST", "/api/1/deals", payload=payload)
        deal = data.get("deal") or data
        if walletable:
            deal["_payment_walletable_name"] = walletable[1]
        return deal


def _today() -> str:
    import datetime
    return datetime.date.today().isoformat()
