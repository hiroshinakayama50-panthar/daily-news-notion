"""
Daily News → Notion
毎朝ニュースを収集し、Claudeで要約してNotionに投稿するスクリプト
"""

import os
import json
import requests
from datetime import datetime, date
import anthropic

# ── 環境変数 ────────────────────────────────────────────
NEWSAPI_KEY       = os.environ["NEWSAPI_KEY"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
NOTION_TOKEN      = os.environ["NOTION_TOKEN"]
NOTION_PARENT_ID  = os.environ["NOTION_PARENT_ID"]  # Daily Newsを置く親ページID

# ── ニュースジャンル設定 ────────────────────────────────
TOPICS = [
    {
        "label": "🤖 テクノロジー・AI",
        "query": "artificial intelligence OR AI technology OR tech",
        "language": "en",
    },
    {
        "label": "💹 ビジネス・経済",
        "query": "business economy market Japan",
        "language": "en",
    },
    {
        "label": "🏔️ 登山・アウトドア",
        "query": "mountaineering climbing outdoor hiking",
        "language": "en",
    },
    {
        "label": "🏎️ F1・モータースポーツ",
        "query": "Formula 1 F1 motorsport racing",
        "language": "en",
    },
]

ARTICLES_PER_TOPIC = 5


# ── NewsAPI でニュース取得 ───────────────────────────────
def fetch_news(topic: dict) -> list[dict]:
    url = "https://newsapi.org/v2/everything"
    params = {
        "q": topic["query"],
        "language": topic["language"],
        "sortBy": "publishedAt",
        "pageSize": ARTICLES_PER_TOPIC,
        "apiKey": NEWSAPI_KEY,
    }
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    articles = resp.json().get("articles", [])
    return [
        {
            "title": a.get("title", ""),
            "description": a.get("description", ""),
            "url": a.get("url", ""),
            "source": a.get("source", {}).get("name", ""),
            "publishedAt": a.get("publishedAt", ""),
        }
        for a in articles
        if a.get("title") and "[Removed]" not in a.get("title", "")
    ]


# ── Claude で要約 ───────────────────────────────────────
def summarize_with_claude(topic_label: str, articles: list[dict]) -> str:
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    articles_text = "\n\n".join(
        f"【{i+1}】{a['title']}\n{a['description']}\nURL: {a['url']}"
        for i, a in enumerate(articles)
    )

    prompt = f"""
以下は「{topic_label}」カテゴリの最新ニュース記事です。

{articles_text}

次の形式で日本語の要約を作成してください：

1. **トップニュース**（最も重要な1本を2〜3文で要約）
2. **その他のポイント**（残りを各1文で箇条書き）
3. **今日の注目ポイント**（このジャンル全体の今日のトレンドを1文でコメント）

簡潔・読みやすく、専門用語は適宜補足してください。
"""

    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1000,
        messages=[{"role": "user", "content": prompt}],
    )
    return message.content[0].text


# ── Notion ページ作成 ────────────────────────────────────
def build_notion_blocks(summaries: list[dict]) -> list[dict]:
    """Notionのブロック配列を構築"""
    today_str = date.today().strftime("%Y年%m月%d日")
    blocks = []

    # ヘッダー
    blocks.append({
        "object": "block",
        "type": "callout",
        "callout": {
            "rich_text": [{"type": "text", "text": {"content": f"📰 {today_str}のDaily News｜自動生成"}}],
            "icon": {"emoji": "📰"},
            "color": "gray_background",
        },
    })
    blocks.append({"object": "block", "type": "divider", "divider": {}})

    for item in summaries:
        # ジャンル見出し
        blocks.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {
                "rich_text": [{"type": "text", "text": {"content": item["label"]}}]
            },
        })

        # 要約テキスト（段落として追加）
        for line in item["summary"].split("\n"):
            line = line.strip()
            if not line:
                continue
            blocks.append({
                "object": "block",
                "type": "paragraph",
                "paragraph": {
                    "rich_text": [{"type": "text", "text": {"content": line}}]
                },
            })

        # 元記事リンク
        blocks.append({
            "object": "block",
            "type": "toggle",
            "toggle": {
                "rich_text": [{"type": "text", "text": {"content": "📎 元記事リンク"}}],
                "children": [
                    {
                        "object": "block",
                        "type": "bulleted_list_item",
                        "bulleted_list_item": {
                            "rich_text": [
                                {
                                    "type": "text",
                                    "text": {
                                        "content": f"[{a['source']}] {a['title']}",
                                        "link": {"url": a["url"]},
                                    },
                                }
                            ]
                        },
                    }
                    for a in item["articles"]
                ],
            },
        })
        blocks.append({"object": "block", "type": "divider", "divider": {}})

    return blocks


def post_to_notion(summaries: list[dict]) -> str:
    today = date.today()
    title = today.strftime("%Y-%m-%d") + " Daily News"

    blocks = build_notion_blocks(summaries)

    # Notion APIは一度に100ブロックまでの制限があるため分割
    def chunks(lst, n):
        for i in range(0, len(lst), n):
            yield lst[i:i + n]

    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    # ページ作成（最初の100ブロック）
    first_chunk = list(chunks(blocks, 100))[0]
    payload = {
        "parent": {"page_id": NOTION_PARENT_ID},
        "properties": {
            "title": {"title": [{"text": {"content": title}}]}
        },
        "children": first_chunk,
    }

    resp = requests.post(
        "https://api.notion.com/v1/pages",
        headers=headers,
        json=payload,
        timeout=30,
    )
    resp.raise_for_status()
    page_id = resp.json()["id"]

    # 残りのブロックを追加
    remaining = list(chunks(blocks, 100))[1:]
    for chunk in remaining:
        requests.patch(
            f"https://api.notion.com/v1/blocks/{page_id}/children",
            headers=headers,
            json={"children": chunk},
            timeout=30,
        ).raise_for_status()

    return resp.json().get("url", "")


# ── メイン ──────────────────────────────────────────────
def main():
    today = date.today().strftime("%Y-%m-%d")
    print(f"=== Daily News 開始: {today} ===\n")

    summaries = []

    for topic in TOPICS:
        print(f"📡 ニュース取得中: {topic['label']}")
        articles = fetch_news(topic)
        if not articles:
            print(f"  → 記事が見つかりませんでした\n")
            continue

        print(f"  → {len(articles)}件取得 / Claude要約中...")
        summary = summarize_with_claude(topic["label"], articles)

        summaries.append({
            "label": topic["label"],
            "summary": summary,
            "articles": articles,
        })
        print(f"  → 要約完了\n")

    if not summaries:
        print("❌ 記事が取得できませんでした。終了します。")
        return

    print("📝 Notionにページ作成中...")
    page_url = post_to_notion(summaries)
    print(f"✅ 完了！\n{page_url}")


if __name__ == "__main__":
    main()
