# Synology NAS ZENKAI デプロイ手順

1. Container Managerをインストール。
2. このフォルダをNASの docker/line-freee へコピー（.env含む、公開しない）。
3. Container Manager→プロジェクト→作成→docker-compose.yml指定→ビルド・起動。
4. DSM→コントロールパネル→ログインポータル→詳細→リバースプロキシ：HTTPS 443/任意ホスト名 → http://localhost:18080。QuickConnect単体では任意コンテナ公開不可、DDNS+証明書が必要。
5. 公開URL確定後 `python3 set_webhook.py https://<host>` でLINE Webhook登録。
6. freee開発者アプリ作成（ユーザー必須）後、個人・法人認可。

注意: 18080を直接インターネット公開しない。リバースプロキシ経由のみ。
