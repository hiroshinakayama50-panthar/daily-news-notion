"""
Daily News → Notion
毎朝ニュースを収集し、Claudeで要約してNotionに投稿するスクリプト
"""

import os
import json
import requests
from datetime import date
import anthropic

# ── 環境変数 ────────────────────────────────────────────
NEWSAPI_KEY       = os.environ["NEWSAPI_KEY"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
NOTION_TOKEN      = os.environ["NOTION_TOKEN"]
NOTION_PARENT_ID  = os.environ["NOTION_PARENT_ID"]

# ── ニュースジャンル設定 ────────────────────────────────
TOPICS = [
    {
        "label": "テクノロジー・AI",
        "emoji": "🤖",
        "color": "blue_background",
        "query": "artificial intelligence OR AI technology OR tech",
        "language": "en",
    },
    {
        "label": "ビジネス・経済",
        "emoji": "💹",
        "color": "green_background",
        "query": "business economy market Japan",
        "language": "en",
    },
    {
        "label": "登山・アウトドア",
        "emoji": "🏔️",
        "color": "brown_background",
        "query": "mountaineering climbing outdoor hiking",
        "language": "en",
    },
    {
        "label": "F1・モータースポーツ",
        "emoji": "🏎️",
        "color": "red_background",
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


# ── Claude で構造化データとして要約 ─────────────────────
def summarize_with_claude(topic: dict, articles: list[dict]) -> dict:
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    articles_text = "\n\n".join(
        f"[{i+1}] {a['title']}\n{a['description']}\nURL: {a['url']}"
        for i, a in enumerate(articles)
    )

    prompt = f"""以下は「{topic['label']}」カテゴリの最新ニュース記事です。

{articles_text}

以下のJSON形式のみで回答してください。マークダウン記法（##、**、---など）は一切使わないこと。
JSONのキー以外に余分なテキストを含めないこと。

{{
  "top_title": "トップニュースの見出し（20文字以内）",
  "top_body": "トップニュースの詳細説明（2〜3文、プレーンテキストのみ）",
  "others": [
    "その他ニュース1（1文、プレーンテキストのみ）",
    "その他ニュース2（1文、プレーンテキストのみ）",
    "その他ニュース3（1文、プレーンテキストのみ）"
  ],
  "trend": "今日のトレンドコメント（1文、プレーンテキストのみ）"
}}"""

    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1000,
        messages=[{"role": "user", "content": prompt}],
    )

    raw = message.content[0].text.strip()
    # JSONフェンスがあれば除去
    raw = raw.replace("```json", "").replace("```", "").strip()
    return json.loads(raw)


# ── Notion ブロック構築 ──────────────────────────────────
def rich_text(content: str, bold: bool = False, color: str = "default") -> dict:
    return {
        "type": "text",
        "text": {"content": content},
        "annotations": {"bold": bold, "color": color},
    }


def build_notion_blocks(summaries: list[dict]) -> list[dict]:
    today_str = date.today().strftime("%Y年%m月%d日")
    blocks = []

    # ─ ヘッダーcallout ─
    blocks.append({
        "object": "block",
        "type": "callout",
        "callout": {
            "rich_text": [
                rich_text(f"{today_str}  |  Daily News  |  自動生成", bold=True),
            ],
            "icon": {"emoji": "📡"},
            "color": "gray_background",
        },
    })
    blocks.append({"object": "block", "type": "divider", "divider": {}})

    for item in summaries:
        data   = item["data"]
        topic  = item["topic"]
        articles = item["articles"]

        # ─ ジャンルcallout（カラーバッジ風） ─
        blocks.append({
            "object": "block",
            "type": "callout",
            "callout": {
                "rich_text": [rich_text(f"{topic['label']}", bold=True)],
                "icon": {"emoji": topic["emoji"]},
                "color": topic["color"],
            },
        })

        # ─ トップニュース見出し ─
        blocks.append({
            "object": "block",
            "type": "heading_3",
            "heading_3": {
                "rich_text": [rich_text(f"🔥 {data['top_title']}", bold=True)],
                "color": "default",
            },
        })

        # ─ トップニュース本文 ─
        blocks.append({
            "object": "block",
            "type": "paragraph",
            "paragraph": {
                "rich_text": [rich_text(data["top_body"])],
            },
        })

        # ─ その他ニュース（箇条書き） ─
        for other in data.get("others", []):
            if other.strip():
                blocks.append({
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {
                        "rich_text": [rich_text(other)],
                    },
                })

        # ─ トレンドコメント ─
        blocks.append({
            "object": "block",
            "type": "quote",
            "quote": {
                "rich_text": [
                    rich_text("💡 ", bold=True),
                    rich_text(data["trend"]),
                ],
            },
        })

        # ─ 元記事リンク（トグル） ─
        blocks.append({
            "object": "block",
            "type": "toggle",
            "toggle": {
                "rich_text": [rich_text("📎 元記事リンク", bold=True)],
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
                    for a in articles
                ],
            },
        })

        blocks.append({"object": "block", "type": "divider", "divider": {}})

    return blocks


# ── Notion ページ投稿 ────────────────────────────────────
def post_to_notion(summaries: list[dict]) -> str:
    today = date.today()
    title = today.strftime("%Y-%m-%d") + " Daily News"
    blocks = build_notion_blocks(summaries)

    def chunks(lst, n):
        for i in range(0, len(lst), n):
            yield lst[i:i + n]

    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    first_chunk = list(chunks(blocks, 100))[0]
    payload = {
        "parent": {"database_id": "fec6675c-7109-41fa-ad02-593482bd4c7f"},
        "icon": {"emoji": "📰"},
        "properties": {
            "Name": {"title": [{"text": {"content": title}}]},
            "Date": {"date": {"start": today.strftime("%Y-%m-%d")}},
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

    for chunk in list(chunks(blocks, 100))[1:]:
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
        data = summarize_with_claude(topic, articles)

        summaries.append({
            "topic": topic,
            "data": data,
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
