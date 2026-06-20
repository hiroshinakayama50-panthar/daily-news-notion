# 📰 Daily News → Notion

毎朝7時に4ジャンルのニュースを自動収集し、Claudeで要約してNotionに投稿するツール。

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

## カスタマイズ

### ジャンル変更

`news_fetcher.py` の `TOPICS` リストを編集：

```python
TOPICS = [
    {
        "label": "🤖 テクノロジー・AI",
        "query": "artificial intelligence OR AI technology",
        "language": "en",
    },
    # 追加・変更したいジャンルをここに
]
```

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
| Anthropic API | 約$1.60（≒230円） |
