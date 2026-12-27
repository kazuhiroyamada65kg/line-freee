#!/usr/bin/env python3
"""Receipt field extraction.

Provider order:
  1. Anthropic API (ANTHROPIC_API_KEY) - vision
  2. OpenAI API (OPENAI_API_KEY) - vision
  3. tesseract OCR on PATH (Japanese) - regex fallback for date/amount

Returns dict: {"date": "YYYY-MM-DD"|None, "amount": int|None,
               "partner": str|None, "description": str|None}
"""
import base64
import json
import os
import re
import subprocess
import tempfile
import urllib.request

PROMPT = (
    "このレシート画像から次の項目を読み取り、JSONだけを返してください。\n"
    '{"date": "YYYY-MM-DD", "amount": 合計金額(整数・税込), '
    '"partner": "店名・支払先", "description": "品目の要約"}\n'
    "読み取れない項目は null にしてください。"
)


def _result(date=None, amount=None, partner=None, description=None):
    return {"date": date, "amount": amount,
            "partner": partner, "description": description}


def _parse_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return _result()
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return _result()
    amount = d.get("amount")
    if isinstance(amount, str):
        amount = int(re.sub(r"[^0-9]", "", amount) or 0) or None
    return _result(d.get("date"), amount, d.get("partner"), d.get("description"))


def _anthropic(image: bytes) -> dict:
    model = os.environ.get("EXTRACT_MODEL", "claude-sonnet-4-5")
    body = json.dumps({
        "model": model,
        "max_tokens": 512,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image",
                 "source": {"type": "base64", "media_type": "image/jpeg",
                            "data": base64.b64encode(image).decode()}},
                {"type": "text", "text": PROMPT},
            ],
        }],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body, method="POST",
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"],
                 "anthropic-version": "2023-06-01",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    text = "".join(b.get("text", "") for b in data.get("content", []))
    return _parse_json(text)


def _openai(image: bytes) -> dict:
    model = os.environ.get("EXTRACT_MODEL", "gpt-4o-mini")
    b64 = base64.b64encode(image).decode()
    body = json.dumps({
        "model": model,
        "max_tokens": 512,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url",
                 "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ],
        }],
    }).encode()
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions", data=body, method="POST",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    text = data["choices"][0]["message"]["content"]
    return _parse_json(text)


def _tesseract(image: bytes) -> dict:
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
        f.write(image)
        path = f.name
    try:
        out = subprocess.run(
            ["tesseract", path, "stdout", "-l", "jpn+eng"],
            capture_output=True, text=True, timeout=120)
        text = out.stdout
    finally:
        os.unlink(path)
    date = None
    m = re.search(r"(20\d{2})[/年.\-](\d{1,2})[/月.\-](\d{1,2})", text)
    if m:
        date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    amount = None
    amounts = []
    for line in text.splitlines():
        if any(k in line for k in ("合計", "お支払", "金額", "¥", "￥")):
            nums = re.findall(r"[¥￥]?\s?(\d{1,3}(?:,\d{3})+|\d{3,})", line)
            amounts += [int(n.replace(",", "")) for n in nums]
    if amounts:
        amount = max(amounts)
    return _result(date, amount, None, None)


def extract_receipt(image: bytes) -> dict:
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return _anthropic(image)
        except Exception:  # noqa: BLE001 - fall through to next provider
            pass
    if os.environ.get("OPENAI_API_KEY"):
        try:
            return _openai(image)
        except Exception:  # noqa: BLE001
            pass
    try:
        return _tesseract(image)
    except Exception:  # noqa: BLE001
        return _result()
