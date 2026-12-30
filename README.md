# LINE → freee レシート入力ボット

LINE公式アカウントにレシート写真を送ると、内容を読み取り、
「1：個人 / 2：法人」と支払い方法
「1：現金 / 2：カード / 3：銀行口座 / 4：電子マネー / 5：未払い」
を確認してから、該当する freee アカウントに
経費（取引＋領収書添付＋支払い口座）を登録するボット。
支払い口座は freee の口座（walletable）から種別で自動選択する
（現金=wallet、カード=credit_card、銀行=bank_account、
電子マネーは名前一致、なければ現金。見つからなければ未払いで登録）。

## ファイル
- `server.py` — LINE Webhook サーバー（標準ライブラリのみ）
- `extract.py` — レシート読み取り（Anthropic / OpenAI Vision、なければ tesseract）
- `freee_client.py` — freee 会計 API クライアント
- `freee_auth.py` — freee OAuth 認可（アカウントごとに1回）
- `tokens.json` — freee リフレッシュトークン（自動生成・秘匿）
- `data/` — 受信画像と会話状態

## 必要な環境変数
- `LINE_CHANNEL_SECRET`, `LINE_CHANNEL_ACCESS_TOKEN`
- `FREEE_CLIENT_ID`, `FREEE_CLIENT_SECRET`
- `FREEE_REDIRECT_URI`（freeeアプリ登録と一致させる）
- `SETUP_TOKEN`（/auth 開始用の合言葉）
- `ANTHROPIC_API_KEY` または `OPENAI_API_KEY`（読み取り用、任意）
- `FREEE_DEFAULT_ACCOUNT_NAME`（任意、既定: 消耗品費）
- `FREEE_WALLETABLE_CASH` / `_CARD` / `_BANK` / `_EMONEY`
  （任意、支払い口座を名前で指定したい場合）

## セットアップ手順
1. LINE Developers で Messaging API チャネルを作成し、
   チャネルシークレットとアクセストークンを発行
2. freee 開発者ポータルでアプリを作成し、クライアントID/シークレットを取得
3. サーバー起動後、ブラウザで `/auth/personal?key=<SETUP_TOKEN>` を開き、
   個人アカウントで認可（`/callback` で自動保存）。`/auth/corporate?key=...`
   も法人アカウントで同様に実施。SETUP_TOKEN は推測できない文字列を
   環境変数に設定すること（未設定だと /auth は使えない）
4. サーバーを起動し、公開HTTPSの /webhook を LINE の Webhook URL に設定

## 起動
```
python3 server.py   # PORT 環境変数、既定 8080
```

## 注意（Render無料枠）
ファイルシステムは永続ではないため、再デプロイで `tokens.json`（freee連携）と
会話状態が消える。消えたら `/auth/personal`・`/auth/corporate` から再連携する。
永続ディスクを使う場合は `TOKENS_FILE` / `DATA_DIR` をそのマウント先に向ける。
