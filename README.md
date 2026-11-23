# 📰 Daily News → Notion

毎朝6:17(JST)に4ジャンルのニュースを自動収集し、Claudeで要約してNotionに投稿するツール。

## 必要なもの

| サービス | 取得先 | 用途 |
|---------|--------|------|
| NewsAPI Key | https://newsapi.org | ニュース収集 |
| Anthropic API Key | https://console.anthropic.com | Claude要約 |
| Notion Integration Token | https://www.notion.so/my-integrations | Notion投稿 |
| Notion 親ページID | 下記参照 | 投稿先ページ |

---

## セットアップ手順

### 1. Notion Integration の作成

1. https://www.notion.so/my-integrations にアクセス
2. 「新しいインテグレーション」を作成
3. **Internal Integration Token** をコピー
4. Daily Newsを置きたいNotionページを開き、右上「…」→「コネクト」でインテグレーションを追加

### 2. Notion 親ページIDの取得

NotionページのURLから取得：
```
https://www.notion.so/My-Page-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
                                ↑ この32文字がページID
```
ハイフン区切りで `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx` の形式でも可。

### 3. GitHubリポジトリの作成

```bash
git init
git add .
git commit -m "Initial commit"
gh repo create daily-news-notion --private --push
```

### 4. GitHub Secrets の設定

リポジトリの **Settings → Secrets and variables → Actions** で以下を追加：

| Secret名 | 値 |
|----------|----|
| `NEWSAPI_KEY` | NewsAPIのAPIキー |
| `ANTHROPIC_API_KEY` | AnthropicのAPIキー |
| `NOTION_TOKEN` | Notion Integration Token |
| `NOTION_PARENT_ID` | NotionページID |

### 5. 動作確認

GitHubのActionsタブ → `Daily News → Notion` → `Run workflow` で手動実行してテスト。

---

## 配信の仕組み(DAYBREAK P1)

- NewsAPI(英語)と日本語RSSから、**直近72時間**の記事を集める
- URLを正規化して重複を除き、**前日以前に配信した記事は出さない**(`data/seen_urls.json`、14日保持)
- 新着0件のカテゴリは表示しない
- Notion に1日1ページ投稿し、`docs/news.json`(閲覧アプリ用)を出力
- Actions が `data/seen_urls.json` と `docs/news.json` を毎朝コミットする
  → 手元で作業する前に `git pull` すること

## 手元での確認

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v   # ユニットテスト(キー不要)
python news_fetcher.py --fetch-only       # 取得と選別の結果だけ表示(費用ゼロ)
python news_fetcher.py --dry-run          # 要約まで実行し news.dry-run.json に出力
                                          # (Notion投稿・seen更新なし、要 ANTHROPIC_API_KEY)
```

## カスタマイズ

### ジャンル・RSSの変更

`news_fetcher.py` の `TOPICS` リストを編集(`feeds` に日本語RSSのURLを並べる)。
P2 で Notion の設定DBに移行予定。

### 実行時刻の変更

`.github/workflows/daily_news.yml` の cron を変更：

```yaml
# 毎朝6時（JST）にしたい場合
- cron: "0 21 * * *"

# 毎朝8時（JST）にしたい場合
- cron: "0 23 * * *"
```

> JST = UTC + 9時間

---

## Notionの出力例

```
📰 2026年06月20日のDaily News｜自動生成
─────────────────────────────────
## 🤖 テクノロジー・AI
1. トップニュース
   ...
2. その他のポイント
   - ...
3. 今日の注目ポイント
   ...
📎 元記事リンク（トグル）

## 💹 ビジネス・経済
...
```

---

## コスト目安

| サービス | 月額 |
|---------|------|
| GitHub Actions | 無料 |
| NewsAPI | 無料 |
| Notion | 無料 |
| Anthropic API | 約$3前後(各カテゴリ最大8件・1日4回の要約) |
