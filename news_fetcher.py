"""
DAYBREAK (旧 Daily News → Notion)
毎朝ニュースを収集し、Claudeで要約して Notion に投稿し、news.json を出力するスクリプト

P1 の変更点:
- 日本語RSSを追加(NewsAPI と併用)
- 直近72時間の記事だけを対象にする
- URLを正規化して重複を除外し、配信済みURLは data/seen_urls.json で翌日以降は除外
- 新着0件のカテゴリは出力しない
- docs/news.json を出力(P3 の閲覧アプリ用)
- 日付を JST で扱う(Actions は UTC で動くため)

使い方:
  python news_fetcher.py               # 本番(Notion 投稿・seen 更新・news.json 出力)
  python news_fetcher.py --fetch-only  # 取得と重複除外の結果だけ表示(API キー不要、費用ゼロ)
  python news_fetcher.py --dry-run     # Claude 要約まで行い news.dry-run.json に出力
                                       # (Notion 投稿と seen 更新はしない)
"""

import argparse
import html
import json
import os
import re
import sys
from calendar import timegm
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

# ── 基本設定 ────────────────────────────────────────────
JST = timezone(timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent

NOTION_DATABASE_ID = "fec6675c-7109-41fa-ad02-593482bd4c7f"
CLAUDE_MODEL = "claude-sonnet-4-6"

LOOKBACK_HOURS = 72          # この時間より古い記事は対象外
MAX_ARTICLES_PER_TOPIC = 8   # Claude に渡す最大件数(費用の上限にもなる)
NEWSAPI_PAGE_SIZE = 20       # 重複除外で減る分を見込んで多めに取る
SEEN_RETENTION_DAYS = 14     # 配信済みURLを覚えておく日数
SEEN_PATH = BASE_DIR / "data" / "seen_urls.json"
NEWS_JSON_PATH = BASE_DIR / "docs" / "news.json"
DRY_RUN_JSON_PATH = BASE_DIR / "news.dry-run.json"

HTTP_HEADERS = {"User-Agent": "DAYBREAK/1.0 (+https://github.com/hiroshinakayama50-panthar)"}

# ── ニュースジャンル設定 ────────────────────────────────
# P2 で Notion の設定DBに移す予定。feeds は日本語RSS。
TOPICS = [
    {
        "id": "tech",
        "label": "テクノロジー・AI",
        "emoji": "🤖",
        "color": "blue_background",
        "query": "artificial intelligence OR AI technology OR tech",
        "language": "en",
        "feeds": [
            "https://rss.itmedia.co.jp/rss/2.0/aiplus.xml",
            "https://www.publickey1.jp/atom.xml",
        ],
    },
    {
        "id": "business",
        "label": "ビジネス・経済",
        "emoji": "💹",
        "color": "green_background",
        "query": "business economy market Japan",
        "language": "en",
        "feeds": [
            "https://rss.itmedia.co.jp/rss/2.0/business.xml",
            "https://toyokeizai.net/list/feed/rss",
        ],
    },
    {
        "id": "outdoor",
        "label": "登山・アウトドア",
        "emoji": "🏔️",
        "color": "brown_background",
        "query": "mountaineering climbing outdoor hiking",
        "language": "en",
        "feeds": [
            "https://yamahack.com/feed",
        ],
    },
    {
        "id": "f1",
        "label": "F1・モータースポーツ",
        "emoji": "🏎️",
        "color": "red_background",
        "query": "Formula 1 F1 motorsport racing",
        "language": "en",
        "feeds": [
            "https://www.as-web.jp/f1/feed",
            "https://jp.motorsport.com/rss/f1/news/",
        ],
    },
]


# ── 日付ユーティリティ ──────────────────────────────────
def now_jst() -> datetime:
    return datetime.now(JST)


def today_jst() -> date:
    return now_jst().date()


def parse_iso(value: str) -> datetime | None:
    """NewsAPI の publishedAt(例: 2026-11-23T10:00:00Z)を aware datetime に。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ── URL 正規化 ──────────────────────────────────────────
TRACKING_PARAMS = {
    "fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "ref", "ref_src",
    "cmpid", "ncid", "ocid", "spm", "from", "rss", "feed",
}


def normalize_url(url: str) -> str:
    """重複判定用のキー。http/https・www・末尾スラッシュ・追跡用パラメータ・#以降の差を吸収する。"""
    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/") or "/"
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    )
    return urlunsplit(("https", host, path, urlencode(query), ""))


def normalize_title(title: str, source: str = "") -> str:
    """同じ記事が別URLで配信されたときの簡易重複判定用。
    末尾の「 - 媒体名」「 | 媒体名」は、媒体名が source と一致するときだけ除去する
    (「〇〇 - 前編」「〇〇 - 後編」を同じ記事と誤判定しないため)。"""
    t = (title or "").strip()
    if source:
        for sep in (" - ", " | ", " ｜ "):
            suffix = f"{sep}{source}"
            if t.endswith(suffix):
                t = t[: -len(suffix)]
                break
    return re.sub(r"[\s\W_]+", "", t).lower()


def clean_text(value: str, limit: int = 300) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text[:limit]


# ── 取得: NewsAPI ───────────────────────────────────────
def fetch_newsapi(topic: dict, since: datetime) -> list[dict]:
    api_key = os.environ.get("NEWSAPI_KEY")
    if not api_key:
        print("  ⚠ NEWSAPI_KEY がないため NewsAPI をスキップ")
        return []
    params = {
        "q": topic["query"],
        "language": topic["language"],
        "from": since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        "sortBy": "publishedAt",
        "pageSize": NEWSAPI_PAGE_SIZE,
        "apiKey": api_key,
    }
    try:
        resp = requests.get("https://newsapi.org/v2/everything", params=params, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  ⚠ NewsAPI 取得失敗: {e}")
        return []
    results = []
    for a in resp.json().get("articles", []):
        title = a.get("title") or ""
        if not title or "[Removed]" in title:
            continue
        results.append({
            "title": title,
            "description": clean_text(a.get("description") or ""),
            "url": a.get("url") or "",
            "source": (a.get("source") or {}).get("name") or "NewsAPI",
            "published": parse_iso(a.get("publishedAt") or ""),
            "lang": topic["language"],
        })
    return results


# ── 取得: RSS ──────────────────────────────────────────
def parse_feed_entries(content: bytes, feed_url: str) -> list[dict]:
    import feedparser

    parsed = feedparser.parse(content)
    feed_title = parsed.feed.get("title") or urlsplit(feed_url).netloc
    results = []
    for e in parsed.entries:
        title = clean_text(e.get("title") or "", 200)
        link = e.get("link") or ""
        stamp = e.get("published_parsed") or e.get("updated_parsed")
        if not title or not link or not stamp:
            continue  # 日付がない記事は新しさを判定できないので除外
        results.append({
            "title": title,
            "description": clean_text(e.get("summary") or ""),
            "url": link,
            "source": feed_title,
            "published": datetime.fromtimestamp(timegm(stamp), tz=timezone.utc),
            "lang": "ja",
        })
    return results


def fetch_rss(feed_url: str) -> list[dict]:
    try:
        resp = requests.get(feed_url, headers=HTTP_HEADERS, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  ⚠ RSS 取得失敗 {feed_url}: {e}")
        return []
    try:
        return parse_feed_entries(resp.content, feed_url)
    except Exception as e:  # 壊れたフィードで全体を止めない
        print(f"  ⚠ RSS 解析失敗 {feed_url}: {e}")
        return []


# ── 配信済みURLの記録 ───────────────────────────────────
def load_seen(path: Path, today: date) -> dict[str, str]:
    """{正規化URL: 初回配信日(YYYY-MM-DD)}。保持期間を過ぎたものは捨てる。"""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        print(f"  ⚠ {path.name} を読めなかったため空として扱います")
        return {}
    cutoff = (today - timedelta(days=SEEN_RETENTION_DAYS)).isoformat()
    return {k: v for k, v in data.items() if isinstance(v, str) and v >= cutoff}


def save_seen(path: Path, seen: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(dict(sorted(seen.items())), ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )


def is_already_delivered(key: str, seen: dict[str, str], today: date) -> bool:
    """前日以前に配信済みなら True。今日配信した分は再実行時にもう一度出す。"""
    first = seen.get(key)
    return first is not None and first < today.isoformat()


# ── 選別: 期間・重複・配信済み ─────────────────────────
def select_articles(
    candidates: list[dict],
    since: datetime,
    seen: dict[str, str],
    today: date,
    used_keys: set[str],
    used_titles: set[str],
    stats: dict | None = None,
) -> list[dict]:
    """新しい順に並べ、条件を満たすものを最大 MAX_ARTICLES_PER_TOPIC 件返す。
    used_keys / used_titles はカテゴリをまたいだ重複除外のため呼び出し側と共有する。"""
    stats = stats if stats is not None else {}
    for k in ("old", "dup", "seen"):
        stats.setdefault(k, 0)

    ordered = sorted(
        candidates,
        key=lambda a: a.get("published") or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    picked = []
    for a in ordered:
        published = a.get("published")
        if published is None or published < since:
            stats["old"] += 1
            continue
        key = normalize_url(a["url"])
        tkey = normalize_title(a["title"], a.get("source", ""))
        if not key or key in used_keys or (tkey and tkey in used_titles):
            stats["dup"] += 1
            continue
        if is_already_delivered(key, seen, today):
            stats["seen"] += 1
            continue
        if len(picked) >= MAX_ARTICLES_PER_TOPIC:
            stats["over"] = stats.get("over", 0) + 1  # 上限超過(ログの件数を正しく出すため最後まで数える)
            continue
        used_keys.add(key)
        if tkey:
            used_titles.add(tkey)
        picked.append({**a, "key": key})
    return picked


def collect_topic(topic: dict, since: datetime, seen, today, used_keys, used_titles):
    candidates = fetch_newsapi(topic, since)
    for feed in topic.get("feeds", []):
        candidates.extend(fetch_rss(feed))
    stats: dict = {}
    picked = select_articles(candidates, since, seen, today, used_keys, used_titles, stats)
    print(
        f"  → 候補 {len(candidates)}件 / 古い {stats['old']} / 重複 {stats['dup']}"
        f" / 配信済み {stats['seen']} / 上限超過 {stats.get('over', 0)} / 採用 {len(picked)}件"
    )
    return picked


# ── Claude で要約 ──────────────────────────────────────
def extract_json(raw: str) -> dict:
    raw = raw.replace("```json", "").replace("```", "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("JSON が見つかりません")
    return json.loads(raw[start:end + 1])


def build_prompt(topic: dict, articles: list[dict]) -> str:
    articles_text = "\n\n".join(
        f"[{i + 1}] ({a['source']}) {a['title']}\n{a['description']}"
        for i, a in enumerate(articles)
    )
    n = len(articles)
    return f"""以下は「{topic['label']}」カテゴリの直近のニュース記事です(全{n}件、日本語と英語が混在)。

{articles_text}

以下のJSON形式のみで回答してください。マークダウン記法は使わず、JSON以外のテキストを含めないこと。
items には全{n}件を番号順に含めること。英語記事も日本語で書くこと。

{{
  "top_index": トップニュースに選んだ記事番号(整数),
  "top_title": "トップニュースの見出し(20文字以内)",
  "top_body": "トップニュースの詳細説明(2〜3文)",
  "items": [
    {{"index": 1, "title_ja": "日本語の見出し(30文字以内)", "summary": "要約(1文、60文字以内)"}}
  ],
  "trend": "このカテゴリの今日のトレンドコメント(1文)"
}}"""


def summarize_with_claude(client, topic: dict, articles: list[dict]) -> dict:
    """記事ごとの要約を付けた dict を返す。2回失敗したら要約なしで続行する。"""
    prompt = build_prompt(topic, articles)
    last_error = None
    for _ in range(2):
        try:
            message = client.messages.create(
                model=CLAUDE_MODEL,
                max_tokens=1500,
                messages=[{"role": "user", "content": prompt}],
            )
            return merge_summary(articles, extract_json(message.content[0].text))
        except Exception as e:
            last_error = e
    print(f"  ⚠ 要約に失敗したため見出しのみで出力します: {last_error}")
    return merge_summary(articles, {})


def merge_summary(articles: list[dict], data: dict) -> dict:
    by_index = {}
    for it in data.get("items") or []:
        try:
            by_index[int(it.get("index"))] = it
        except (TypeError, ValueError):
            continue
    items = []
    for i, a in enumerate(articles, start=1):
        s = by_index.get(i, {})
        items.append({
            **a,
            "title_ja": (s.get("title_ja") or a["title"]).strip(),
            "summary": (s.get("summary") or a["description"][:80]).strip(),
        })
    try:
        top_index = int(data.get("top_index") or 1)
    except (TypeError, ValueError):
        top_index = 1
    if not 1 <= top_index <= len(items):
        top_index = 1
    top = items[top_index - 1]
    return {
        "top_index": top_index,
        "top_title": (data.get("top_title") or top["title_ja"]).strip(),
        "top_body": (data.get("top_body") or top["summary"]).strip(),
        "trend": (data.get("trend") or "").strip(),
        "items": items,
    }


# ── Notion ブロック構築 ──────────────────────────────────
def rich_text(content: str, bold: bool = False, color: str = "default", url: str | None = None) -> dict:
    text = {"content": content[:2000]}
    if url:
        text["link"] = {"url": url}
    return {"type": "text", "text": text, "annotations": {"bold": bold, "color": color}}


def build_notion_blocks(sections: list[dict], today: date) -> list[dict]:
    today_str = today.strftime("%Y年%m月%d日")
    blocks = [
        {
            "object": "block",
            "type": "callout",
            "callout": {
                "rich_text": [rich_text(f"{today_str}  |  DAYBREAK  |  自動生成", bold=True)],
                "icon": {"emoji": "📡"},
                "color": "gray_background",
            },
        },
        {"object": "block", "type": "divider", "divider": {}},
    ]

    for sec in sections:
        topic, data = sec["topic"], sec["data"]
        items = data["items"]
        top = items[data["top_index"] - 1]

        blocks.append({
            "object": "block",
            "type": "callout",
            "callout": {
                "rich_text": [rich_text(topic["label"], bold=True)],
                "icon": {"emoji": topic["emoji"]},
                "color": topic["color"],
            },
        })
        blocks.append({
            "object": "block",
            "type": "heading_3",
            "heading_3": {"rich_text": [rich_text(f"🔥 {data['top_title']}", bold=True, url=top["url"])]},
        })
        blocks.append({
            "object": "block",
            "type": "paragraph",
            "paragraph": {"rich_text": [rich_text(data["top_body"])]},
        })
        for i, it in enumerate(items, start=1):
            if i == data["top_index"]:
                continue
            blocks.append({
                "object": "block",
                "type": "bulleted_list_item",
                "bulleted_list_item": {
                    # 空文字の rich_text 要素は送らない(Notion API に弾かれないように)
                    "rich_text": [rich_text(it["title_ja"], bold=True, url=it["url"])]
                    + ([rich_text(f" — {it['summary']}")] if it["summary"] else []),
                },
            })
        if data["trend"]:
            blocks.append({
                "object": "block",
                "type": "quote",
                "quote": {"rich_text": [rich_text("💡 ", bold=True), rich_text(data["trend"])]},
            })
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
                            "rich_text": [rich_text(f"[{it['source']}] {it['title']}", url=it["url"])]
                        },
                    }
                    for it in items
                ],
            },
        })
        blocks.append({"object": "block", "type": "divider", "divider": {}})

    return blocks


# ── Notion ページ投稿 ────────────────────────────────────
def notion_headers() -> dict:
    return {
        "Authorization": f"Bearer {os.environ['NOTION_TOKEN']}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }


def find_today_page(today: date) -> str | None:
    """Date が今日のページがすでにあれば URL を返す(1日1ページを守るため)。
    確認自体に失敗した場合は None を返し、投稿は続行する。"""
    try:
        resp = requests.post(
            f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query",
            headers=notion_headers(),
            json={
                "filter": {"property": "Date", "date": {"equals": today.isoformat()}},
                "page_size": 1,
            },
            timeout=30,
        )
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  ⚠ 既存ページの確認に失敗(投稿は続行): {e}")
        return None
    results = resp.json().get("results", [])
    return (results[0].get("url") or "(URL不明)") if results else None


def post_to_notion(sections: list[dict], today: date) -> str:
    title = today.strftime("%Y-%m-%d") + " Daily News"
    blocks = build_notion_blocks(sections, today)
    chunks = [blocks[i:i + 100] for i in range(0, len(blocks), 100)]
    headers = notion_headers()
    payload = {
        "parent": {"database_id": NOTION_DATABASE_ID},
        "icon": {"emoji": "📰"},
        "properties": {
            "Name": {"title": [{"text": {"content": title}}]},
            "Date": {"date": {"start": today.isoformat()}},
        },
        "children": chunks[0],
    }
    resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=payload, timeout=30)
    resp.raise_for_status()
    page_id = resp.json()["id"]
    for chunk in chunks[1:]:
        requests.patch(
            f"https://api.notion.com/v1/blocks/{page_id}/children",
            headers=headers,
            json={"children": chunk},
            timeout=30,
        ).raise_for_status()
    return resp.json().get("url", "")


# ── news.json ─────────────────────────────────────────
def build_news_json(sections: list[dict], today: date, generated_at: datetime) -> dict:
    categories = []
    for sec in sections:
        topic, data = sec["topic"], sec["data"]
        top = data["items"][data["top_index"] - 1]
        categories.append({
            "id": topic["id"],
            "label": topic["label"],
            "emoji": topic["emoji"],
            "top": {"title": data["top_title"], "body": data["top_body"], "url": top["url"]},
            "trend": data["trend"],
            "items": [
                {
                    "title": it["title_ja"],
                    "original_title": it["title"],
                    "summary": it["summary"],
                    "url": it["url"],
                    "source": it["source"],
                    "lang": it["lang"],
                    "published_at": it["published"].astimezone(JST).isoformat(timespec="minutes"),
                }
                for it in data["items"]
            ],
        })
    return {
        "app": "DAYBREAK",
        "schema_version": 1,
        "date": today.isoformat(),
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "categories": categories,
    }


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ── メイン ──────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DAYBREAK ニュース収集")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fetch-only", action="store_true", help="取得と選別の結果だけ表示する")
    mode.add_argument("--dry-run", action="store_true", help="要約まで行い Notion 投稿と seen 更新はしない")
    args = parser.parse_args(argv)

    generated_at = now_jst()
    today = generated_at.date()
    since = generated_at - timedelta(hours=LOOKBACK_HOURS)
    print(f"=== DAYBREAK 開始: {today} (対象: {since:%m/%d %H:%M} JST 以降) ===\n")

    seen = load_seen(SEEN_PATH, today)
    used_keys: set[str] = set()
    used_titles: set[str] = set()

    client = None
    if not args.fetch_only:
        import anthropic
        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    sections = []
    for topic in TOPICS:
        print(f"📡 {topic['label']}")
        articles = collect_topic(topic, since, seen, today, used_keys, used_titles)
        if not articles:
            print("  → 新着なし。このカテゴリは表示しません\n")
            continue
        if args.fetch_only:
            for a in articles:
                print(f"    - {a['published'].astimezone(JST):%m/%d %H:%M} [{a['source']}] {a['title'][:60]}")
            print()
            continue
        print("  → Claude 要約中...")
        data = summarize_with_claude(client, topic, articles)
        sections.append({"topic": topic, "data": data})
        print("  → 要約完了\n")

    if args.fetch_only:
        return 0

    if not sections:
        print("❌ 新着記事がありませんでした。終了します。")
        return 0

    news = build_news_json(sections, today, generated_at)

    if args.dry_run:
        write_json(DRY_RUN_JSON_PATH, news)
        print(f"🧪 dry-run: {DRY_RUN_JSON_PATH.name} に出力しました(Notion 投稿・seen 更新なし)")
        return 0

    existing = find_today_page(today)
    if existing:
        print(f"⏭ 今日の Notion ページは作成済みのため投稿をスキップ: {existing}")
    else:
        print("📝 Notion にページ作成中...")
        page_url = post_to_notion(sections, today)
        print(f"✅ Notion: {page_url}")

    # Notion 投稿に成功してから配信済みとして記録する
    for sec in sections:
        for it in sec["data"]["items"]:
            seen.setdefault(it["key"], today.isoformat())
    save_seen(SEEN_PATH, seen)
    write_json(NEWS_JSON_PATH, news)
    print(f"✅ {NEWS_JSON_PATH} / {SEEN_PATH} を更新しました")
    return 0


if __name__ == "__main__":
    sys.exit(main())
