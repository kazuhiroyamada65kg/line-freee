#!/usr/bin/env python3
"""Receipt field extraction.

Provider order:
  1. Anthropic API (ANTHROPIC_API_KEY) - vision
  2. OpenAI API (OPENAI_API_KEY) - vision
  3. tesseract OCR on PATH (Japanese) - regex fallback for date/amount

Returns dict: {"date": "YYYY-MM-DD"|None, "amount": int|None,
               "partner": str|None, "description": str|None,
               "account": 勘定科目名|None, "text": OCR全文}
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


# 勘定科目の判定ルール（キーワード -> 科目）。上から順に当てる。
ACCOUNT_RULES = [
    ("旅費交通費", ("タクシー", "電車", "バス", "高速", "駐車", "ガソリン",
                    "給油", "ENEOS", "出光", "シェル", "航空", "新幹線", "ETC")),
    ("通信費", ("携帯", "スマホ", "インターネット", "プロバイダ", "切手",
                "郵便", "ゆうパック", "宅急便", "ヤマト", "佐川")),
    ("新聞図書費", ("書店", "本屋", "Amazon Kindle", "kindle", "新聞", "雑誌")),
    ("会議費", ("カフェ", "コーヒー", "喫茶", "スターバックス", "ドトール")),
    ("交際費", ("居酒屋", "レストラン", "飲食", "寿司", "焼肉", "ラーメン",
                "食堂", "弁当", "スーパー", "コンビニ", "セブン", "ローソン",
                "ファミリーマート")),
    ("消耗品費", ("文具", "事務", "ホームセンター", "ドラッグ", "薬局",
                  "100円", "ダイソー", "ケーブル", "電池", "工具")),
    ("支払手数料", ("手数料", "振込", "サブスク", "月額", "プラン")),
    ("修繕費", ("修理", "修繕", "メンテナンス")),
    ("地代家賃", ("家賃", "賃料", "駐車場代")),
    ("水道光熱費", ("電気", "ガス", "水道", "電力")),
    ("保険料", ("保険",)),
    ("租税公課", ("税", "印紙", "自動車税")),
]
ACCOUNT_NAMES = [name for name, _ in ACCOUNT_RULES] + ["雑費", "外注工賃",
    "広告宣伝費", "荷造運賃", "車両費", "福利厚生費", "研修費", "諸会費"]


def classify(text):
    """OCR全文から勘定科目を推定する。"""
    if not text:
        return None
    for name, keywords in ACCOUNT_RULES:
        if any(k in text for k in keywords):
            return name
    return None


def _result(date=None, amount=None, partner=None, description=None,
            account=None, text=None):
    return {"date": date, "amount": amount,
            "partner": partner, "description": description,
            "account": account, "text": text}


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
    desc = d.get("description")
    partner = d.get("partner")
    return _result(d.get("date"), amount, partner, desc,
                   account=classify(" ".join(x for x in (partner, desc) if x)))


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


def _preprocess(image: bytes):
    """PillowでOCR向けに整えた画像バイト列のリストを返す。"""
    try:
        from PIL import Image, ImageOps, ImageFilter
        import io
        im = Image.open(io.BytesIO(image)).convert("L")
        if im.width < 2000:
            im = im.resize((im.width * 2, im.height * 2))
        im = ImageOps.autocontrast(im)
        sharp = im.filter(ImageFilter.SHARPEN)
        thresh = sharp.point(lambda x: 255 if x > 160 else 0)
        out = []
        for variant in (sharp, thresh):
            buf = io.BytesIO()
            variant.save(buf, format="PNG")
            out.append(buf.getvalue())
        return out
    except Exception:  # noqa: BLE001
        return [image]


def _ocr_once(image: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(image)
        path = f.name
    try:
        out = subprocess.run(
            ["tesseract", path, "stdout", "-l", "jpn+eng", "--psm", "6"],
            capture_output=True, text=True, timeout=120)
        return out.stdout
    finally:
        os.unlink(path)


def _tesseract(image: bytes) -> dict:
    texts = [_ocr_once(v) for v in _preprocess(image)]
    text = "\n".join(texts)
    date = None
    m = re.search(r"(20\d{2})\s*[/年.\-]\s*(\d{1,2})\s*[/月.\-]\s*(\d{1,2})", text)
    if m:
        date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    amount = None
    total_amounts, other_amounts = [], []
    for line in text.splitlines():
        nums = [int(n.replace(",", "")) for n in
                re.findall(r"[¥￥]\s?(\d{1,3}(?:,\d{3})+|\d{3,6})", line)]
        nums = [n for n in nums if 10 <= n <= 999999]
        if any(k in line for k in ("合計", "TOTAL", "お支払", "お買上", "金額")):
            total_amounts += nums
            # ¥なしでも合計行の数字を拾う
            plain = [int(n.replace(",", "")) for n in
                     re.findall(r"(\d{1,3}(?:,\d{3})+)", line)]
            total_amounts += [n for n in plain if 10 <= n <= 999999]
        else:
            other_amounts += nums
    if total_amounts:
        amount = max(total_amounts)
    elif other_amounts:
        amount = max(other_amounts)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # 店名らしき行: 先頭付近で数字・記号だけではない行
    partner = None
    for store in ("ワークマン", "セブンイレブン", "セブン-イレブン", "ローソン",
                  "ファミリーマート", "イオン", "マツモトキヨシ", "ウエルシア",
                  "ドラッグストア", "ホームセンター", "カインズ", "コメリ",
                  "ダイソー", "セリア", "ユニクロ", "無印良品", "ニトリ",
                  "ヤマダデンキ", "ビックカメラ", "ヨドバシ", "エディオン",
                  "ENEOS", "出光", "スターバックス", "ドトール", "マクドナルド",
                  "すき家", "吉野家", "松屋", "ガスト", "サイゼリヤ"):
        if store in text:
            partner = store
            break
    for ln in lines[:6] if not partner else []:
        if len(ln) >= 2 and not re.fullmatch(r"[\d\s:/.\-¥￥,]+", ln):
            partner = ln[:40]
            break
    # 品目らしき行: 金額を含む行を最大3つ
    items = []
    for ln in lines:
        if re.search(r"\d{2,}", ln) and not any(
                k in ln for k in ("合計", "お支払", "お釣", "預り", "税")):
            items.append(ln[:40])
        if len(items) >= 3:
            break
    description = " / ".join(items) if items else None
    return _result(date, amount, partner, description,
                   account=classify(text), text=text)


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
