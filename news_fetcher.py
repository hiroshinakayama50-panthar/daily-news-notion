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

P2 の変更点:
- カテゴリを Notion の設定DB「DAYBREAK カテゴリ設定」から読む(Enabled の行だけ、最大8件)
- 読めなかったときは前回読めた設定(data/categories.json)→ 内蔵の DEFAULT_TOPICS の順に使う
- カテゴリ数が増えても1日の要約対象は合計 ARTICLE_BUDGET 件まで(費用を一定に保つ)

P6 の変更点:
- RSS の見出しから末尾の「 | 分類 | 媒体名」(東洋経済など)や「 - 媒体名」(Google ニュース)を除去
- 半角の「｢｣､｡･」を全角に揃える
- --probe-feeds で、追加したいRSSの直近の新着件数を確認できる(費用ゼロ)

使い方:
  python news_fetcher.py               # 本番(Notion 投稿・seen 更新・news.json 出力)
  python news_fetcher.py --fetch-only  # 取得と重複除外の結果だけ表示(Anthropic キー不要、費用ゼロ)
  python news_fetcher.py --dry-run     # Claude 要約まで行い news.dry-run.json に出力
                                       # (Notion 投稿と seen 更新はしない)
  python news_fetcher.py --show-categories  # 使われるカテゴリ設定だけ表示
  python news_fetcher.py --probe-feeds URL [URL ...]  # RSSごとに直近72時間の新着件数を表示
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

# カテゴリ設定DB(秘密情報ではないのでコードに置く。Actions の変数で上書きも可)
CATEGORIES_DB_ID = os.environ.get("DAYBREAK_CATEGORIES_DB_ID") or "425ac7c3-d2da-8170-a12b-ef4446e8deb5"
MAX_CATEGORIES = 8           # 有効にできるカテゴリの上限
ARTICLE_BUDGET = 32          # 1日に要約する記事の合計上限(4カテゴリ×8件=P1と同じ費用)
MIN_ARTICLES_PER_TOPIC = 3

LOOKBACK_HOURS = 72          # この時間より古い記事は対象外
MAX_ARTICLES_PER_TOPIC = 8   # 1カテゴリで Claude に渡す最大件数
NEWSAPI_PAGE_SIZE = 20       # 重複除外で減る分を見込んで多めに取る
SEEN_RETENTION_DAYS = 14     # 配信済みURLを覚えておく日数
SEEN_PATH = BASE_DIR / "data" / "seen_urls.json"
CATEGORIES_CACHE_PATH = BASE_DIR / "data" / "categories.json"
NEWS_JSON_PATH = BASE_DIR / "docs" / "news.json"
DRY_RUN_JSON_PATH = BASE_DIR / "news.dry-run.json"

HTTP_HEADERS = {"User-Agent": "DAYBREAK/1.0 (+https://github.com/hiroshinakayama50-panthar)"}

# ── ニュースジャンル設定(内蔵の初期値) ────────────────
# 通常は Notion の設定DBを使う。DBも前回の設定も読めないときだけこれを使う。
DEFAULT_TOPICS = [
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

NOTION_COLORS = {"blue", "green", "brown", "red", "orange", "yellow", "purple", "pink", "gray"}
KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


# ── カテゴリ設定の読み込み(Notion 設定DB) ─────────────
def _plain_text(prop: dict | None) -> str:
    """title / rich_text プロパティを1つの文字列に。"""
    if not prop:
        return ""
    parts = prop.get(prop.get("type") or "", []) or []
    return "".join(p.get("plain_text") or (p.get("text") or {}).get("content", "") for p in parts).strip()


def parse_feeds(value: str) -> tuple[list[str], list[str]]:
    """改行・空白・カンマ区切りの URL を (有効なもの, 無効なもの) に分ける。重複は除く。"""
    valid, invalid = [], []
    for token in re.split(r"[\s,、]+", value or ""):
        if not token:
            continue
        if re.match(r"^https?://[^/\s]+", token):
            if token not in valid:
                valid.append(token)
        else:
            invalid.append(token)
    return valid, invalid


def parse_category_page(page: dict) -> tuple[dict | None, str | None]:
    """設定DBの1行を topic dict に変換する。使えない行は (None, 理由) を返す。"""
    props = page.get("properties") or {}
    label = _plain_text(props.get("Label"))
    if not label:
        return None, "Label が空"

    query = _plain_text(props.get("Query"))
    feeds, bad_feeds = parse_feeds(_plain_text(props.get("Feeds")))
    if not query and not feeds:
        return None, f"「{label}」は Query も Feeds も空"

    key = _plain_text(props.get("Key")).lower()
    if not KEY_PATTERN.match(key):
        # Key 未入力・不正なときはページIDから作る(行を消さない限り変わらない)
        key = "c" + (page.get("id") or "").replace("-", "")[:8]

    color = ((props.get("Color") or {}).get("select") or {}).get("name") or "gray"
    if color not in NOTION_COLORS:
        color = "gray"
    language = ((props.get("Language") or {}).get("select") or {}).get("name") or "en"

    icon = page.get("icon") or {}
    emoji = icon.get("emoji") if icon.get("type") == "emoji" else None

    order = (props.get("Order") or {}).get("number")
    topic = {
        "id": key,
        "label": label,
        "emoji": emoji or "📰",
        "color": f"{color}_background",
        "query": query,
        "language": language,
        "feeds": feeds,
        "order": order if isinstance(order, (int, float)) else 999,
    }
    warning = f"「{label}」の Feeds で URL ではない値を無視: {', '.join(bad_feeds)}" if bad_feeds else None
    return topic, warning


def topics_from_pages(pages: list[dict]) -> tuple[list[dict], list[str]]:
    """有効な行を並べ替え、Key の重複を避け、上限 MAX_CATEGORIES 件にして返す。"""
    topics, warnings = [], []
    for page in pages:
        if page.get("archived") or page.get("in_trash"):
            continue
        if not ((page.get("properties") or {}).get("Enabled") or {}).get("checkbox"):
            continue
        topic, note = parse_category_page(page)
        if note:
            warnings.append(note)
        if topic:
            topics.append(topic)

    topics.sort(key=lambda t: (t["order"], t["label"]))
    used = set()
    for t in topics:
        if t["id"] in used:
            warnings.append(f"Key「{t['id']}」が重複しているため「{t['label']}」の Key を自動で振り直しました")
            t["id"] = f"{t['id']}-{len(used) + 1}"
        used.add(t["id"])
    if len(topics) > MAX_CATEGORIES:
        dropped = [t["label"] for t in topics[MAX_CATEGORIES:]]
        warnings.append(f"有効なカテゴリが{MAX_CATEGORIES}件を超えたため除外: {', '.join(dropped)}")
        topics = topics[:MAX_CATEGORIES]
    return topics, warnings


def fetch_category_pages() -> list[dict]:
    """設定DBの全行を取得する(失敗時は例外)。"""
    pages, cursor = [], None
    while True:
        body: dict = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        resp = requests.post(
            f"https://api.notion.com/v1/databases/{CATEGORIES_DB_ID}/query",
            headers=notion_headers(),
            json=body,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        pages.extend(data.get("results", []))
        if not data.get("has_more"):
            return pages
        cursor = data.get("next_cursor")


def load_cached_topics(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    topics = data.get("categories") if isinstance(data, dict) else None
    if not isinstance(topics, list):
        return []
    return [t for t in topics if isinstance(t, dict) and t.get("id") and t.get("label")]


def save_cached_topics(path: Path, topics: list[dict], fetched_at: datetime) -> None:
    write_json(path, {"fetched_at": fetched_at.isoformat(timespec="seconds"), "categories": topics})


def load_topics(cache_path: Path = CATEGORIES_CACHE_PATH, save_cache: bool = False,
                now: datetime | None = None) -> tuple[list[dict], str]:
    """(カテゴリ一覧, 取得元) を返す。取得元は notion / cache / default。
    Notion から読めて有効な行が0件なら、意図的に全部オフにしたとみなして空を返す。"""
    if not os.environ.get("NOTION_TOKEN"):
        print("  ⚠ NOTION_TOKEN がないため設定DBは読みません")
    else:
        try:
            pages = fetch_category_pages()
            enabled_rows = sum(
                1 for p in pages
                if ((p.get("properties") or {}).get("Enabled") or {}).get("checkbox")
                and not (p.get("archived") or p.get("in_trash"))
            )
            topics, warnings = topics_from_pages(pages)
            for w in warnings:
                print(f"  ⚠ {w}")
            if topics:
                if save_cache:
                    save_cached_topics(cache_path, topics, now or now_jst())
                return topics, "notion"
            if enabled_rows == 0:
                return [], "notion"
            print("  ⚠ 有効な行はあるが、どれも設定が不完全なため使えません")
        except (requests.RequestException, ValueError) as e:
            print(f"  ⚠ カテゴリ設定DBの読み込みに失敗: {e}")

    cached = load_cached_topics(cache_path)
    if cached:
        print(f"  → 前回の設定({cache_path.name})を使います")
        return cached, "cache"
    print("  → 内蔵の初期設定を使います")
    return [dict(t) for t in DEFAULT_TOPICS], "default"


def per_topic_limit(n_topics: int) -> int:
    """カテゴリ数に応じた1カテゴリあたりの上限。合計を ARTICLE_BUDGET 以内に抑える。"""
    if n_topics <= 0:
        return MAX_ARTICLES_PER_TOPIC
    return max(MIN_ARTICLES_PER_TOPIC, min(MAX_ARTICLES_PER_TOPIC, ARTICLE_BUDGET // n_topics))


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


HALFWIDTH_PUNCT = str.maketrans({"｢": "「", "｣": "」", "､": "、", "｡": "。", "･": "・"})
TITLE_SEPARATORS = re.compile(r"\s+[|｜]\s+")
SECTION_LABEL_MAX = 12  # これより長い末尾の区切りは「分類名」ではなく見出しの一部とみなす


def _same_source(segment: str, source: str) -> bool:
    a = re.sub(r"\s+", "", segment).lower()
    b = re.sub(r"\s+", "", source).lower()
    return bool(a and b) and (a == b or a in b or b in a)


def clean_feed_title(title: str, feed_title: str = "", entry_source: str = "") -> str:
    """RSS の見出しを読みやすく整える。
    - 半角の「｢｣､｡･」を全角に揃える
    - 末尾の「 - 媒体名」を除去(Google ニュースのように記事ごとの媒体名があるとき)
    - 末尾の「 | 分類 | 媒体名」「 | 媒体名」を除去(東洋経済オンラインなど)
      分類名は媒体名を除けたときだけ、短い(SECTION_LABEL_MAX 文字以下)ものに限って除く"""
    t = (title or "").translate(HALFWIDTH_PUNCT).strip()
    if entry_source:
        for sep in (" - ", " – ", " — "):
            suffix = f"{sep}{entry_source}"
            if t.endswith(suffix) and len(t) > len(suffix):
                t = t[: -len(suffix)].rstrip()
                break
    parts = TITLE_SEPARATORS.split(t)
    if len(parts) >= 2 and feed_title and _same_source(parts[-1], feed_title):
        parts = parts[:-1]
        if len(parts) >= 2 and len(parts[-1]) <= SECTION_LABEL_MAX:
            parts = parts[:-1]
        t = " | ".join(parts).strip()
    return t


# ── 取得: NewsAPI ───────────────────────────────────────
def fetch_newsapi(topic: dict, since: datetime) -> list[dict]:
    if not topic.get("query"):
        return []  # Query 未設定のカテゴリは RSS のみ
    api_key = os.environ.get("NEWSAPI_KEY")
    if not api_key:
        print("  ⚠ NEWSAPI_KEY がないため NewsAPI をスキップ")
        return []
    params = {
        "q": topic["query"],
        "language": topic.get("language") or "en",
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
            "lang": topic.get("language") or "en",
        })
    return results


# ── 取得: RSS ──────────────────────────────────────────
def parse_feed_entries(content: bytes, feed_url: str) -> list[dict]:
    import feedparser

    parsed = feedparser.parse(content)
    feed_title = parsed.feed.get("title") or urlsplit(feed_url).netloc
    results = []
    for e in parsed.entries:
        entry_source = (e.get("source") or {}).get("title") or ""
        title = clean_feed_title(clean_text(e.get("title") or "", 200), feed_title, entry_source)
        link = e.get("link") or ""
        stamp = e.get("published_parsed") or e.get("updated_parsed")
        if not title or not link or not stamp:
            continue  # 日付がない記事は新しさを判定できないので除外
        results.append({
            "title": title,
            "description": clean_text(e.get("summary") or ""),
            "url": link,
            "source": entry_source or feed_title,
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
    limit: int = MAX_ARTICLES_PER_TOPIC,
) -> list[dict]:
    """新しい順に並べ、条件を満たすものを最大 limit 件返す。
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
        if len(picked) >= limit:
            stats["over"] = stats.get("over", 0) + 1  # 上限超過(ログの件数を正しく出すため最後まで数える)
            continue
        used_keys.add(key)
        if tkey:
            used_titles.add(tkey)
        picked.append({**a, "key": key})
    return picked


def collect_topic(topic: dict, since: datetime, seen, today, used_keys, used_titles,
                  limit: int = MAX_ARTICLES_PER_TOPIC):
    candidates = fetch_newsapi(topic, since)
    for feed in topic.get("feeds", []):
        candidates.extend(fetch_rss(feed))
    stats: dict = {}
    picked = select_articles(candidates, since, seen, today, used_keys, used_titles, stats, limit)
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
            "color": (topic.get("color") or "gray_background").replace("_background", ""),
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
def probe_feeds(urls: list[str]) -> int:
    """取得元を追加する前の確認用。各RSSの件数・直近72時間の新着件数・見出しの例を表示する。"""
    now = now_jst()
    since = now - timedelta(hours=LOOKBACK_HOURS)
    print(f"=== RSS 確認 ({since:%m/%d %H:%M} JST 以降を新着として数える) ===\n")
    for url in urls:
        entries = fetch_rss(url)
        fresh = [e for e in entries if e["published"] >= since]
        fresh.sort(key=lambda e: e["published"], reverse=True)
        print(f"■ {url}")
        print(f"  全{len(entries)}件 / 直近{LOOKBACK_HOURS}時間 {len(fresh)}件")
        for e in fresh[:5]:
            print(f"    - {e['published'].astimezone(JST):%m/%d %H:%M} [{e['source']}] {e['title'][:60]}")
        print()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DAYBREAK ニュース収集")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fetch-only", action="store_true", help="取得と選別の結果だけ表示する")
    mode.add_argument("--dry-run", action="store_true", help="要約まで行い Notion 投稿と seen 更新はしない")
    mode.add_argument("--show-categories", action="store_true", help="使われるカテゴリ設定だけ表示する")
    mode.add_argument("--probe-feeds", nargs="+", metavar="URL",
                      help="RSSごとに直近の新着件数と見出しの例を表示する(配信はしない)")
    args = parser.parse_args(argv)

    if args.probe_feeds:
        return probe_feeds(args.probe_feeds)

    generated_at = now_jst()
    today = generated_at.date()
    since = generated_at - timedelta(hours=LOOKBACK_HOURS)
    print(f"=== DAYBREAK 開始: {today} (対象: {since:%m/%d %H:%M} JST 以降) ===\n")

    production = not (args.fetch_only or args.dry_run or args.show_categories)
    print("🗂 カテゴリ設定を読み込み中...")
    topics, source = load_topics(save_cache=production, now=generated_at)
    limit = per_topic_limit(len(topics))
    print(f"  → 取得元: {source} / {len(topics)}カテゴリ / 1カテゴリ最大{limit}件")
    for t in topics:
        print(f"    {t['emoji']} {t['label']} [{t['id']}] NewsAPI:{'あり' if t.get('query') else 'なし'}"
              f" RSS:{len(t.get('feeds', []))}本")
    print()
    if args.show_categories:
        return 0
    if not topics:
        print("❌ 有効なカテゴリがありません(設定DBで Enabled をオンにしてください)。終了します。")
        return 0

    seen = load_seen(SEEN_PATH, today)
    used_keys: set[str] = set()
    used_titles: set[str] = set()

    client = None
    if not args.fetch_only:
        import anthropic
        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    sections = []
    for topic in topics:
        print(f"📡 {topic['label']}")
        articles = collect_topic(topic, since, seen, today, used_keys, used_titles, limit)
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
