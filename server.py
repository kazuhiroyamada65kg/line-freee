#!/usr/bin/env python3
"""LINE -> freee receipt entry bot.

Flow:
  1. User sends a receipt photo to the LINE official account.
  2. Bot downloads the image, extracts date/amount/partner/description.
  3. Bot replies with the extraction summary and asks: 1 = personal, 2 = corporate.
  4. User replies 1 or 2, then chooses a payment method
     (1 = cash, 2 = card, 3 = bank, 4 = e-money, 5 = unpaid).
  5. Bot uploads the receipt to that freee account's file box and creates an
     expense deal (with payment from the matching walletable) with the
     receipt attached, then replies with the result.

Stdlib only. Configuration via environment variables (see README.md).
State is kept in data/state.json; images in data/receipts/.
"""
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
DATA = Path(os.environ.get("DATA_DIR", BASE / "data"))
RECEIPTS = DATA / "receipts"
STATE_FILE = DATA / "state.json"
TOKENS_FILE = Path(os.environ.get("TOKENS_FILE", BASE / "tokens.json"))

sys.path.insert(0, str(BASE))
from extract import extract_receipt, ACCOUNT_NAMES          # noqa: E402
from freee_client import FreeeClient, FreeeError  # noqa: E402
from token_store import load_tokens as _load_tokens, save_tokens, persistence_mode  # noqa: E402

LINE_API = "https://api.line.me/v2/bot"
LINE_DATA_API = "https://api-data.line.me/v2/bot"

CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
CHANNEL_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")

# account key -> label shown to the user
ACCOUNTS = {"1": "personal", "2": "corporate"}
LABELS = {"personal": "個人", "corporate": "法人"}

# payment choice -> (key passed to freee_client, label shown to the user)
PAYMENTS = {
    "1": ("cash", "現金"),
    "2": ("card", "カード"),
    "3": ("bank", "銀行口座"),
    "4": ("emoney", "電子マネー"),
    "5": ("unpaid", "未払い"),
}
PAYMENT_ALIASES = {
    "現金": "1", "カード": "2", "クレジットカード": "2", "クレカ": "2",
    "銀行": "3", "銀行口座": "3", "口座": "3", "振込": "3",
    "電子マネー": "4", "paypay": "4", "PayPay": "4", "suica": "4",
    "未払い": "5", "未払": "5",
}
PAYMENT_PROMPT = (
    "支払い方法はどれですか？\n"
    "1：現金\n2：カード\n3：銀行口座\n4：電子マネー\n5：未払い\n"
    "（数字で返信してください）"
)


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2))


def line_headers() -> dict:
    return {"Authorization": f"Bearer {CHANNEL_TOKEN}"}


def line_reply(reply_token: str, text: str) -> None:
    body = json.dumps({
        "replyToken": reply_token,
        "messages": [{"type": "text", "text": text[:4900]}],
    }).encode()
    req = urllib.request.Request(
        f"{LINE_API}/message/reply", data=body, method="POST",
        headers={**line_headers(), "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30)


def line_push(user_id: str, text: str) -> None:
    body = json.dumps({
        "to": user_id,
        "messages": [{"type": "text", "text": text[:4900]}],
    }).encode()
    req = urllib.request.Request(
        f"{LINE_API}/message/push", data=body, method="POST",
        headers={**line_headers(), "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30)


def line_download(message_id: str) -> bytes:
    req = urllib.request.Request(
        f"{LINE_DATA_API}/message/{message_id}/content",
        headers=line_headers())
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def verify_signature(body: bytes, signature: str) -> bool:
    if not CHANNEL_SECRET:
        return False
    digest = hmac.new(CHANNEL_SECRET.encode(), body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode()
    return hmac.compare_digest(expected, signature or "")


def load_tokens() -> dict:
    return _load_tokens(TOKENS_FILE)


def persist_tokens(tokens: dict) -> str:
    return save_tokens(tokens, TOKENS_FILE)


def freee_client_for(account_key: str) -> FreeeClient:
    tokens = load_tokens()
    entry = tokens.get(account_key)
    if not entry or "refresh_token" not in entry:
        raise FreeeError(f"freee account '{account_key}' is not authorized yet "
                         f"(run freee_auth.py {account_key})")
    return FreeeClient(
        client_id=os.environ["FREEE_CLIENT_ID"],
        client_secret=os.environ["FREEE_CLIENT_SECRET"],
        refresh_token=entry["refresh_token"],
        company_id=entry.get("company_id"),
        tokens_file=TOKENS_FILE,
        account_key=account_key,
        access_token=entry.get("access_token"),
        expires_at=entry.get("expires_at", 0),
        persist_callback=persist_tokens,
    )


def handle_image(event: dict) -> None:
    user_id = event["source"]["userId"]
    message_id = event["message"]["id"]
    reply_token = event["replyToken"]
    image = line_download(message_id)
    RECEIPTS.mkdir(parents=True, exist_ok=True)
    path = RECEIPTS / f"{message_id}.jpg"
    path.write_bytes(image)

    info = extract_receipt(image)
    state = load_state()
    state[user_id] = {"image_path": str(path), "info": info,
                      "stage": "confirm" if info.get("amount") else "amount"}
    save_state(state)

    summary = (
        "レシートを受け取りました。\n"
        f"日付: {info.get('date') or '不明'}\n"
        f"金額: {('¥' + format(info['amount'], ',')) if info.get('amount') else '不明'}\n"
        f"支払先: {info.get('partner') or '不明'}\n"
        f"内容: {info.get('description') or '不明'}\n"
        f"仕分け: {info.get('account') or '未判定（消耗品費）'}\n\n"
    )
    if info.get("amount"):
        summary += ("この文字起こしで合ってますか？\n"
                    "OKなら「ok」、仕分けを直すなら科目名、"
                    "金額を直すなら数字で返信してください。")
    else:
        summary += "金額が読み取れませんでした。合計金額を数字で返信してください（例：1280）"
    line_reply(reply_token, summary)


def _register(reply_token, user_id, state, pending):
    account_key = pending["account"]
    label = LABELS[account_key]
    payment_key, payment_label = PAYMENTS[pending["payment"]]
    info = pending["info"]
    try:
        client = freee_client_for(account_key)
        deal = client.register_expense(
            info=info, image_path=None,
            payment_method=payment_key)
    except FreeeError as e:
        line_reply(reply_token, f"{label}のfreeeへの登録に失敗しました。\n{e}")
        return
    except Exception as e:  # noqa: BLE001
        line_reply(reply_token, f"{label}のfreeeへの登録でエラーが発生しました。\n{e}")
        return
    wallet = deal.get("_payment_walletable_name")
    payment_note = f"（{wallet}）" if wallet else (
        "（支払い口座が見つからず未払いで登録）"
        if payment_key != "unpaid" else "")
    line_reply(
        reply_token,
        f"{label}のfreeeに登録しました。\n"
        f"取引ID: {deal.get('id')}\n"
        f"支払い方法: {payment_label}{payment_note}\n"
        f"仕分け: {info.get('account') or '消耗品費'}\n"
        f"日付: {info.get('date') or '不明'} / "
        f"金額: {('¥' + format(info['amount'], ',')) if info.get('amount') else '不明'}")
    state.pop(user_id, None)
    save_state(state)


def handle_text(event: dict) -> None:
    user_id = event["source"]["userId"]
    text = (event["message"].get("text") or "").strip()
    reply_token = event["replyToken"]
    state = load_state()
    pending = state.get(user_id)
    if pending:
        # infer stage for state saved by older versions
        pending.setdefault(
            "stage", "account" if pending["info"].get("amount") else "amount")

    amount_text = text.replace("¥", "").replace("￥", "").replace(",", "").replace("円", "").strip()
    if pending and pending["stage"] == "amount" \
            and amount_text.isdigit() and int(amount_text) > 2:
        pending["info"]["amount"] = int(amount_text)
        pending["stage"] = "confirm"
        state[user_id] = pending
        save_state(state)
        line_reply(reply_token,
                   f"金額 ¥{int(amount_text):,} で受け付けました。\n"
                   f"仕分け: {pending['info'].get('account') or '未判定（消耗品費）'}\n"
                   "合ってたら「ok」、仕分けを直すなら科目名で返信してください。")
    elif pending and pending["stage"] == "amount":
        line_reply(reply_token,
                   "先に合計金額を数字で返信してください（例：1280）")
    elif pending and pending["stage"] == "confirm" and \
            text.lower() in ("ok", "はい", "合ってる", "あってる"):
        pending["stage"] = "account"
        state[user_id] = pending
        save_state(state)
        line_reply(reply_token,
                   "どちらのfreeeに入れますか？\n1：個人\n2：法人")
    elif pending and pending["stage"] == "confirm" and amount_text.isdigit() \
            and int(amount_text) > 2:
        pending["info"]["amount"] = int(amount_text)
        state[user_id] = pending
        save_state(state)
        line_reply(reply_token,
                   f"金額を ¥{int(amount_text):,} に直しました。合ってたら「ok」")
    elif pending and pending["stage"] == "confirm" and text in ACCOUNT_NAMES:
        pending["info"]["account"] = text
        state[user_id] = pending
        save_state(state)
        line_reply(reply_token,
                   f"仕分けを「{text}」にしました。合ってたら「ok」")
    elif pending and pending["stage"] == "confirm":
        line_reply(reply_token,
                   "直す場合は金額を数字、仕分けは科目名"
                   "（例：消耗品費、交際費、旅費交通費）で返信してください。\n"
                   "合ってたら「ok」です。")
    elif pending and pending["stage"] == "account" and text not in ACCOUNTS \
            and len(text) <= 12 and text.endswith(("費", "料", "賃", "税", "課")):
        # 勘定科目名を直接返信したら仕分けを上書き
        pending["info"]["account"] = text
        state[user_id] = pending
        save_state(state)
        line_reply(reply_token,
                   f"仕分けを「{text}」にしました。\n"
                   "どちらのfreeeに入れますか？\n1：個人\n2：法人")
    elif pending and pending["stage"] == "account" and text in ACCOUNTS:
        pending["account"] = ACCOUNTS[text]
        pending["stage"] = "payment"
        state[user_id] = pending
        save_state(state)
        line_reply(reply_token,
                   f"{LABELS[pending['account']]}ですね。\n" + PAYMENT_PROMPT)
    elif pending and pending["stage"] == "account":
        line_reply(reply_token,
                   "どちらのfreeeに入れますか？\n1：個人\n2：法人\n（数字で返信してください）")
    elif pending and pending["stage"] == "payment":
        choice = PAYMENT_ALIASES.get(text, text)
        if choice in PAYMENTS:
            pending["payment"] = choice
            state[user_id] = pending
            save_state(state)
            _register(reply_token, user_id, state, pending)
        else:
            line_reply(reply_token, PAYMENT_PROMPT)
    elif text in ACCOUNTS:
        line_reply(reply_token, "先にレシートの写真を送ってください。")
    else:
        line_reply(reply_token,
                   "レシートの写真を送ると、freeeへの入力をお手伝いします。")



FREEE_AUTH_URL = "https://accounts.secure.freee.co.jp/public_api/authorize"
FREEE_TOKEN_URL = "https://accounts.secure.freee.co.jp/public_api/token"
SETUP_TOKEN = os.environ.get("SETUP_TOKEN", "")
REDIRECT_URI = os.environ.get(
    "FREEE_REDIRECT_URI", "https://line-freee.onrender.com/callback")


def _state_sig(account: str, ts: str) -> str:
    key = (SETUP_TOKEN + os.environ.get("FREEE_CLIENT_SECRET", "")).encode()
    return hmac.new(key, f"{account}.{ts}".encode(), hashlib.sha256).hexdigest()[:32]


def make_state(account: str) -> str:
    ts = str(int(time.time()))
    return f"{account}.{ts}.{_state_sig(account, ts)}"


def parse_state(state: str):
    """Return account key if state is signed and fresh (30 min), else None."""
    parts = (state or "").split(".")
    if len(parts) != 3 or parts[0] not in LABELS or not SETUP_TOKEN:
        return None
    account, ts, sig = parts
    if not ts.isdigit() or abs(time.time() - int(ts)) > 1800:
        return None
    if not hmac.compare_digest(sig, _state_sig(account, ts)):
        return None
    return account


def exchange_code(account: str, code: str) -> None:
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code",
        "client_id": os.environ["FREEE_CLIENT_ID"],
        "client_secret": os.environ["FREEE_CLIENT_SECRET"],
        "code": code,
        "redirect_uri": REDIRECT_URI,
    }).encode()
    req = urllib.request.Request(FREEE_TOKEN_URL, data=body, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read())
    tokens = load_tokens()
    entry = tokens.get(account, {})
    entry["refresh_token"] = data["refresh_token"]
    entry["access_token"] = data.get("access_token")
    import time as _t
    entry["expires_at"] = _t.time() + int(data.get("expires_in", 86400))
    tokens[account] = entry
    persist_tokens(tokens)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        if self.path.startswith("/setup/register"):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query)
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
                return
            try:
                req = json.loads(body)
                client = freee_client_for(req["account"])
                deal = client.register_expense(
                    info=req["info"], image_path=None,
                    payment_method=req.get("payment"))
                self._send(200, json.dumps(
                    {"id": deal.get("id"),
                     "wallet": deal.get("_payment_walletable_name")}),
                    "application/json")
            except Exception as e:  # noqa: BLE001
                self._send(500, str(e))
            return
        if self.path.startswith("/setup/pay"):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query)
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
                return
            try:
                req = json.loads(body)
                client = freee_client_for(req.get("account", "corporate"))
                client._refresh()
                cid = client.resolve_company_id()
                data = client._call(
                    "POST", f"/api/1/deals/{req['deal_id']}/payments", {
                        "company_id": cid,
                        "date": req["date"],
                        "from_walletable_id": req["walletable_id"],
                        "from_walletable_type": req.get(
                            "walletable_type", "bank_account"),
                        "amount": req["amount"],
                    })
                self._send(200, json.dumps(data)[:500],
                           "application/json")
            except Exception as e:  # noqa: BLE001
                self._send(500, str(e))
            return
        if self.path.startswith("/setup/journal") or \
                self.path.startswith("/setup/delete_deal"):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query)
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
                return
            try:
                req = json.loads(body)
                client = freee_client_for(req.get("account", "corporate"))
                client._refresh()
                cid = client.resolve_company_id()
                if self.path.startswith("/setup/delete_deal"):
                    data = client._call(
                        "DELETE", f"/api/1/deals/{req['deal_id']}",
                        {"company_id": cid})
                else:
                    debit = client._pick_account_item(cid, req["debit"])
                    credit = client._pick_account_item(cid, req["credit"])
                    tax = client._pick_tax_code(cid)
                    data = client._call("POST", "/api/1/manual_journals", {
                        "company_id": cid, "manual_journal": {
                        "issue_date": req["date"],
                        "details": [
                            {"entry_side": "debit",
                             "account_item_id": debit,
                             "tax_code": tax,
                             "amount": req["amount"],
                             "description": req.get("description", "")},
                            {"entry_side": "credit",
                             "account_item_id": credit,
                             "tax_code": 0,
                             "amount": req["amount"],
                             "description": req.get("description", "")},
                        ]}})
                self._send(200, json.dumps(data)[:800],
                           "application/json")
            except Exception as e:  # noqa: BLE001
                self._send(500, str(e))
            return
        if self.path.startswith("/inbox"):
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query)
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
                return
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            DATA.mkdir(parents=True, exist_ok=True)
            (DATA / "inbox-latest.jpg").write_bytes(body)
            import time as _t
            (DATA / "inbox-meta.json").write_text(json.dumps(
                {"ts": _t.time(), "size": len(body)}))
            self._send(200, "ok")
            return
        if self.path != "/webhook":
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        signature = self.headers.get("X-Line-Signature", "")
        if not verify_signature(body, signature):
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        try:
            payload = json.loads(body)
            for event in payload.get("events", []):
                if event.get("type") != "message":
                    continue
                msg_type = event["message"].get("type")
                if msg_type == "image":
                    handle_image(event)
                elif msg_type == "text":
                    handle_text(event)
        except Exception as e:  # noqa: BLE001
            print(f"webhook error: {e}", file=sys.stderr, flush=True)

    def _send(self, code, text, content_type="text/plain; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/health":
            self._send(200, "ok")
        elif parsed.path == "/setup/tokens":
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
            else:
                self._send(200, json.dumps(load_tokens()),
                           "application/json")
        elif parsed.path == "/setup/token-status":
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
            else:
                toks = load_tokens()
                self._send(200, json.dumps({
                    "persistence": persistence_mode(),
                    "accounts": {k: {"has_refresh_token": bool(v.get("refresh_token")),
                                     "expires_at": v.get("expires_at")}
                                 for k, v in toks.items()},
                }), "application/json")
        elif parsed.path == "/setup/walletables":
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
            else:
                try:
                    client = freee_client_for(
                        (query.get("account") or ["corporate"])[0])
                    client._refresh()
                    cid = client.resolve_company_id()
                    data = client._call("GET", "/api/1/walletables",
                                        {"company_id": cid})
                    names = [{"id": w.get("id"), "name": w.get("name"),
                              "type": w.get("type")}
                             for w in data.get("walletables", [])]
                    self._send(200, json.dumps(names, ensure_ascii=False),
                               "application/json")
                except Exception as e:  # noqa: BLE001
                    self._send(500, str(e))
        elif parsed.path == "/setup/balance":
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
            else:
                try:
                    client = freee_client_for(
                        (query.get("account") or ["corporate"])[0])
                    client._refresh()
                    cid = client.resolve_company_id()
                    data = client._call(
                        "GET", "/api/1/reports/trial_bs",
                        {"company_id": cid,
                         "start_date": "2026-01-01",
                         "end_date": "2026-12-31"})
                    self._send(200, json.dumps(data, ensure_ascii=False),
                               "application/json")
                except Exception as e:  # noqa: BLE001
                    self._send(500, str(e))
        elif parsed.path in ("/inbox/latest", "/inbox/meta"):
            key = (query.get("key") or [""])[0]
            if not SETUP_TOKEN or not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
            elif parsed.path == "/inbox/meta":
                f = DATA / "inbox-meta.json"
                self._send(200, f.read_text() if f.exists() else "{}",
                           "application/json")
            else:
                f = DATA / "inbox-latest.jpg"
                if f.exists():
                    data = f.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self._send(404, "empty")
        elif parsed.path.startswith("/auth/"):
            account = parsed.path[len("/auth/"):]
            key = (query.get("key") or [""])[0]
            if account not in LABELS or not SETUP_TOKEN or \
                    not hmac.compare_digest(key, SETUP_TOKEN):
                self._send(403, "forbidden")
                return
            qs = urllib.parse.urlencode({
                "client_id": os.environ.get("FREEE_CLIENT_ID", ""),
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "state": make_state(account),
            })
            self.send_response(302)
            self.send_header("Location", f"{FREEE_AUTH_URL}?{qs}")
            self.end_headers()
        elif parsed.path == "/callback":
            account = parse_state((query.get("state") or [""])[0])
            code = (query.get("code") or [""])[0]
            if not account or not code:
                self._send(400, "認可情報が無効か期限切れです。もう一度 /auth から始めてください。")
                return
            try:
                exchange_code(account, code)
            except Exception as e:  # noqa: BLE001
                print(f"callback error: {e}", file=sys.stderr, flush=True)
                self._send(502, "freeeとの連携に失敗しました。もう一度 /auth から始めてください。")
                return
            self._send(200, f"{LABELS[account]}のfreeeと連携できました。この画面は閉じて大丈夫です。")
        else:
            self._send(404, "not found")

    def log_message(self, fmt, *args):  # quiet
        print(f"{self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    DATA.mkdir(parents=True, exist_ok=True)
    print(f"listening on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
