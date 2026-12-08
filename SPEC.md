# 📰 Daily News → Notion 自動投稿ツール

---

## 📝 概要

毎朝7時にNewsAPIから4ジャンルのニュースを自動収集し、Claude APIで日本語要約を生成してNotionに1日1ページ自動投稿するツール。GitHub Actionsでスケジュール実行するため、PC起動不要・完全クラウド動作。

---

## ⚙️ 主な機能

- **ニュース収集**: NewsAPI経由で4ジャンル各5記事を毎朝取得
- **AI要約**: Claude（claude-sonnet-4-6）がトップニュース・箇条書き・トレンドコメントを日本語生成
- **Notion自動投稿**: 日付タイトル形式（`2026-06-20 Daily News`）でページ作成
- **元記事リンク**: トグル形式でソースURLを格納
- **スケジュール実行**: GitHub Actions cron（毎朝UTC 22:00 = JST 7:00）
- **手動実行**: GitHub Actions UIから `workflow_dispatch` で任意実行可能

### 収集ジャンル
| ジャンル | クエリキーワード |
|----------|----------------|
| 🤖 テクノロジー・AI | artificial intelligence OR AI technology OR tech |
| 💹 ビジネス・経済 | business economy market Japan |
| 🏔️ 登山・アウトドア | mountaineering climbing outdoor hiking |
| 🏎️ F1・モータースポーツ | Formula 1 F1 motorsport racing |

---

## 💬 元プロンプト / 会話リンク

> 「特定の種類のニュースや情報を定期的にひろいNotionに貼り付けてDailyNews化する。GitHub Actionsでスケジュールタスクとして設定したい。」

---

## 🖼️ スクリーンショット

*(初回実行後にNotionページのスクリーンショットを添付)*

---

## ✨ 改善・追加実装ウィッシュリスト

- □ [高] 日本語ニュースソース対応（NHK・日経RSSフィード）
- □ [高] NewsAPIが使えない場合のRSSフィードへのフォールバック
- □ [中] Notionデータベース形式への移行（タグ・カテゴリでフィルタ可能に）
- □ [中] ジャンルごとの重要度スコアリング
- ■ [中] 配信完了の通知(P7: Web Push で実装。LINE は見送り)
- □ [低] 週次サマリーページの自動生成

---

## 🐛 不具合・修正ログ

| 内容 | 再現手順 | ステータス | 解決メモ |
|------|----------|-----------|---------|
| *(初回実行後に記録)* | | | |

---

## 💾 コード（GitHub リンク）

*(リポジトリ作成後にリンクを追記)*

### ファイル構成
```
daily-news-notion/
├── news_fetcher.py                  # メインスクリプト
├── .github/
│   └── workflows/
│       └── daily_news.yml           # GitHub Actions設定
└── README.md                        # セットアップ手順
```

### 必要なSecrets（GitHub Settings）
| Secret名 | 用途 |
|----------|------|
| `NEWSAPI_KEY` | NewsAPI認証 |
| `ANTHROPIC_API_KEY` | Claude API認証 |
| `NOTION_TOKEN` | Notion Integration Token |
| `NOTION_PARENT_ID` | 投稿先の親ページID |

### コスト概算
| サービス | 月額 |
|---------|------|
| GitHub Actions | 無料 |
| NewsAPI | 無料 |
| Notion | 無料 |
| Anthropic API | 約$1.60（≒230円） |
