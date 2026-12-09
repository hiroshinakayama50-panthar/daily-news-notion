"""
DAYBREAK P8-B: 毎朝の Podcast(約4分・ナレーター1人)

流れ:
  1. docs/news.json から台本を作る(Claude Haiku 5.5。失敗したら決まった型の台本で続行)
  2. OpenAI gpt-4o-mini-tts で音声にし、ffmpeg で1本の MP3(モノラル 64kbps)にまとめる
  3. MP3 は GitHub Release「podcast」に置く(リポジトリの履歴を膨らませないため)。最新14日分だけ残す
     公開時に pages.yml が Pages の podcast/audio/ に載せ、アプリと Podcast アプリはそちらを再生する
  4. docs/podcast/episodes.json(アプリ用)と docs/podcast/feed.xml(Podcast アプリ用)を書き出す

費用の目安(1日1本・約4分): 台本 約0.1セント + 音声 約6セント → 月2ドル弱

使い方:
  python podcast.py                 # 今日の Podcast を作って公開(作成済みなら何もしない)
  python podcast.py --force         # 作り直す
  python podcast.py --script-only   # 台本だけ作って表示(音声は作らない・OpenAI の費用ゼロ)
  python podcast.py --no-upload     # 音声まで作って手元に保存(Release・フィードは更新しない)
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

BASE_DIR = Path(__file__).resolve().parent
NEWS_PATH = BASE_DIR / "docs" / "news.json"
POD_DIR = BASE_DIR / "docs" / "podcast"
EPISODES_PATH = POD_DIR / "episodes.json"
FEED_PATH = POD_DIR / "feed.xml"

REPO = os.environ.get("GITHUB_REPOSITORY", "hiroshinakayama50-panthar/daily-news-notion")
APP_URL = "https://hiroshinakayama50-panthar.github.io/daily-news-notion/"
FEED_URL = APP_URL + "podcast/feed.xml"
ARTWORK_URL = APP_URL + "podcast/artwork.png"
RELEASE_TAG = "podcast"
KEEP_EPISODES = 14

SCRIPT_MODEL = "claude-haiku-5-5"
SCRIPT_MAX_TOKENS = 8000
TARGET_CHARS = 1300          # 約4分(日本語のナレーションは1分あたり330字前後)
MIN_CHARS, MAX_CHARS = 900, 1700  # 900字未満は途中で切れた台本とみなす
TTS_URL = "https://api.openai.com/v1/audio/speech"
TTS_MODEL = "gpt-4o-mini-tts"
TTS_VOICE = os.environ.get("PODCAST_VOICE") or "coral"
TTS_INSTRUCTIONS = (
    "朝のラジオのニュース番組のアナウンサーとして読んでください。"
    "明るく落ち着いた声で、はっきり、少しゆっくりめに。ニュースの切り替わりでは短く間を取ってください。"
)
CHUNK_CHARS = 600            # gpt-4o-mini-tts の入力上限(2000トークン)に余裕を持たせる
JST = timezone(timedelta(hours=9))
WEEKDAYS = "月火水木金土日"


class PodcastError(RuntimeError):
    pass


# ── 台本 ────────────────────────────────────────────────
def _day_label(d: str) -> tuple[str, str]:
    """("12月10日", "水") を返す。"""
    day = datetime.strptime(d, "%Y-%m-%d")
    return f"{day.month}月{day.day}日", WEEKDAYS[day.weekday()]


def pick_stories(news: dict) -> list[dict]:
    """カテゴリごとにトップ1件+その他1件を選ぶ(約4分に収まる量)。"""
    out = []
    for c in news.get("categories") or []:
        items = c.get("items") or []
        top = c.get("top") or {}
        top_url = top.get("url")
        other = next((it for it in items if it.get("url") != top_url), None)
        stories = []
        if top.get("title"):
            stories.append({"title": top["title"], "body": top.get("body") or ""})
        elif items:
            stories.append({"title": items[0].get("title", ""), "body": items[0].get("summary") or ""})
            other = items[1] if len(items) > 1 else None
        if other:
            stories.append({"title": other.get("title", ""), "body": other.get("summary") or ""})
        if stories:
            out.append({"label": c.get("label") or "", "stories": stories})
    return out


def build_prompt(news: dict) -> str:
    date_label, wd = _day_label(news["date"])
    blocks = []
    for c in pick_stories(news):
        lines = [f"■ {c['label']}"]
        for i, s in enumerate(c["stories"]):
            lines.append(f"{'トップ' if i == 0 else 'その他'}: {s['title']} — {s['body']}")
        blocks.append("\n".join(lines))
    material = "\n\n".join(blocks)
    return f"""あなたは朝のラジオのニュース番組「デイブレイク」の台本作家です。
下の素材だけを使って、ナレーター1人が読み上げる台本を書いてください。

条件:
- 日本語で {TARGET_CHARS}字前後(最大{MAX_CHARS - 200}字)。読み上げて約4分
- 冒頭: 「おはようございます。{date_label}、{wd}曜日のデイブレイクです。」で始め、今日の内容を一言で予告する
- カテゴリの順番は素材のとおり。カテゴリが変わるときは「続いて、〇〇です。」のように案内する
- 各ニュースは2〜3文で、何が起きたかと、なぜ注目かを話し言葉で伝える
- 素材にない事実・数字・人名を足さない。推測で断定しない
- 最後は「以上、今日のデイブレイクでした。いってらっしゃい。」で締める
- 耳で聞いてわかる文にする。英語の略語は必要ならカタカナの読みを添える(例: ABC予想 → エービーシー予想)
- 見出し・記号・箇条書き・絵文字・URL・マークダウンは使わない。段落の区切りは空行だけ
- 台本の本文だけを出力する(前置きや説明は書かない)

素材({news['date']}):
{material}
"""


_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿️‍]")


def clean_script(text: str) -> str:
    """マークダウンや記号を取り除き、段落を整える。"""
    text = _EMOJI.sub("", str(text or ""))
    text = re.sub(r"https?://\S+", "", text)
    lines = []
    for line in text.splitlines():
        line = line.replace("**", "").replace("__", "")  # 太字を先に外す(行頭の * を箇条書きと間違えないため)
        line = re.sub(r"^\s*(#+|[-*・■●◆]|\d+[.)])\s*", "", line).strip()
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def trim_to(text: str, limit: int) -> str:
    """limit 字を超えたら、文の切れ目で切る。"""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    pos = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"))
    return cut[: pos + 1] if pos > 0 else cut


def fallback_script(news: dict) -> str:
    """Claude が使えないときの決まった型の台本。"""
    date_label, wd = _day_label(news["date"])
    paras = [f"おはようございます。{date_label}、{wd}曜日のデイブレイクです。今日の注目ニュースをお伝えします。"]
    for i, c in enumerate(pick_stories(news)):
        lead = f"まずは、{c['label']}です。" if i == 0 else f"続いて、{c['label']}です。"
        body = []
        for s in c["stories"]:
            title = s["title"].rstrip("。")
            body.append(f"{title}。{s['body']}")
        paras.append(lead + "".join(body))
    paras.append("以上、今日のデイブレイクでした。いってらっしゃい。")
    return trim_to(clean_script("\n\n".join(paras)), MAX_CHARS)


def write_script(news: dict, client=None) -> tuple[str, str]:
    """(台本, 作り方) を返す。作り方は "claude" か "template"。"""
    if client is None and os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic

        client = anthropic.Anthropic()
    if client is None:
        print("  ⚠ ANTHROPIC_API_KEY がないため、決まった型の台本にします")
        return fallback_script(news), "template"
    prompt = build_prompt(news)
    last = None
    for _ in range(2):
        try:
            # 台本の前に内部で考える分もトークンを使うので、上限は多めにする(Haiku 5.5 なら 8000 でも約0.4セント)
            msg = client.messages.create(model=SCRIPT_MODEL, max_tokens=SCRIPT_MAX_TOKENS,
                                         messages=[{"role": "user", "content": prompt}])
            usage = getattr(msg, "usage", None)
            stop = getattr(msg, "stop_reason", None)
            kinds = ",".join(sorted({getattr(b, "type", "?") for b in msg.content}))
            if usage:
                print(f"  台本のトークン: 入力 {usage.input_tokens} / 出力 {usage.output_tokens}(終了: {stop} / {kinds})")
            if stop == "max_tokens":
                raise PodcastError("台本が出力の上限で途中で切れました")
            text = clean_script("".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "text") == "text"))
            if len(text) < MIN_CHARS:
                raise PodcastError(f"台本が短すぎます({len(text)}字)")
            return trim_to(text, MAX_CHARS), "claude"
        except Exception as e:  # API エラー・短すぎる台本
            last = e
    print(f"  ⚠ 台本の作成に失敗したため、決まった型の台本にします: {last}")
    return fallback_script(news), "template"


# ── 音声 ────────────────────────────────────────────────
def split_chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """段落→文の順に区切って、limit 字以内のかたまりにする。"""
    chunks, buf = [], ""
    pieces = []
    for para in text.split("\n\n"):
        para = para.strip()
        if not para:
            continue
        if len(para) <= limit:
            pieces.append(para)
        else:
            pieces.extend(s for s in re.split(r"(?<=[。！？])", para) if s)
    for p in pieces:
        if buf and len(buf) + 1 + len(p) > limit:
            chunks.append(buf)
            buf = ""
        buf = f"{buf}\n{p}" if buf else p
        while len(buf) > limit:  # 句点のない長い文の保険
            chunks.append(buf[:limit])
            buf = buf[limit:]
    if buf:
        chunks.append(buf)
    return chunks


def synthesize(chunk: str, api_key: str) -> bytes:
    import requests

    for attempt in range(3):
        r = requests.post(TTS_URL, timeout=120,
                          headers={"Authorization": f"Bearer {api_key}"},
                          json={"model": TTS_MODEL, "voice": TTS_VOICE, "input": chunk,
                                "instructions": TTS_INSTRUCTIONS, "response_format": "mp3"})
        if r.ok and r.content:
            return r.content
        if r.status_code in (429, 500, 502, 503) and attempt < 2:
            import time

            time.sleep(5 * (attempt + 1))
            continue
        raise PodcastError(f"音声合成に失敗しました: HTTP {r.status_code} {r.text[:200]}")
    raise PodcastError("音声合成に失敗しました")


def join_mp3(parts: list[bytes], out: Path) -> float:
    """MP3 をつないで1本にする。戻り値は秒数(ffmpeg がなければ概算)。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    if not shutil.which("ffmpeg"):
        out.write_bytes(b"".join(parts))
        return round(out.stat().st_size / 16000, 1)  # 128kbps 相当で概算
    with tempfile.TemporaryDirectory() as d:
        listing = Path(d) / "list.txt"
        names = []
        for i, data in enumerate(parts):
            p = Path(d) / f"part{i:02d}.mp3"
            p.write_bytes(data)
            names.append(f"file '{p}'")
        listing.write_text("\n".join(names), encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                        "-ac", "1", "-ar", "24000", "-b:a", "64k", "-id3v2_version", "3",
                        "-metadata", "artist=DAYBREAK", str(out)], check=True)
    return probe_duration(out)


def probe_duration(path: Path) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, check=True)
        return round(float(r.stdout.strip()), 1)
    except (OSError, ValueError, subprocess.CalledProcessError):
        return round(path.stat().st_size / 8000, 1)  # 64kbps で概算


# ── エピソード一覧とフィード ────────────────────────────────
def load_episodes(path: Path = EPISODES_PATH) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        eps = data.get("episodes") if isinstance(data, dict) else None
        return [e for e in eps if isinstance(e, dict) and e.get("date")] if isinstance(eps, list) else []
    except (OSError, ValueError):
        return []


def asset_name(date: str) -> str:
    return f"daybreak-{date}.mp3"


def asset_url(date: str) -> str:
    """アプリと Podcast アプリが再生する URL。

    Release の URL は「ダウンロード用ファイル」として配信され iPhone で再生できないため、
    pages.yml が Release の音声を Pages の podcast/audio/ に載せたものを使う。
    """
    return f"{APP_URL}podcast/audio/{asset_name(date)}"


def make_episode(news: dict, script: str, size: int, duration: float, source: str, now: datetime) -> dict:
    date_label, wd = _day_label(news["date"])
    heads = [s["stories"][0]["title"] for s in pick_stories(news)]
    return {
        "date": news["date"],
        "title": f"{date_label}({wd})のデイブレイク",
        "description": " / ".join(heads),
        "url": asset_url(news["date"]),
        "bytes": size,
        "duration": duration,
        "published_at": now.astimezone(JST).isoformat(timespec="seconds"),
        "script_source": source,
        "script": script,
    }


def merge_episodes(episodes: list[dict], new: dict, keep: int = KEEP_EPISODES) -> list[dict]:
    rest = [e for e in episodes if e.get("date") != new["date"]]
    merged = sorted([new] + rest, key=lambda e: e["date"], reverse=True)[:keep]
    # 古い形式(Release の URL)の回も Pages の URL にそろえる
    return [{**e, "url": asset_url(e["date"])} for e in merged]


def save_episodes(episodes: list[dict], path: Path = EPISODES_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"feed": FEED_URL, "episodes": episodes}
    path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _hms(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def build_feed(episodes: list[dict], now: datetime) -> str:
    items = []
    for e in episodes:
        try:
            pub = datetime.fromisoformat(e["published_at"])
        except (KeyError, ValueError):
            pub = datetime.strptime(e["date"], "%Y-%m-%d").replace(hour=7, tzinfo=JST)
        items.append(f"""    <item>
      <title>{escape(e['title'])}</title>
      <description>{escape(e.get('description') or '')}</description>
      <guid isPermaLink="false">daybreak-{escape(e['date'])}</guid>
      <pubDate>{format_datetime(pub)}</pubDate>
      <enclosure url="{escape(e['url'])}" length="{int(e.get('bytes') or 0)}" type="audio/mpeg"/>
      <itunes:duration>{_hms(float(e.get('duration') or 0))}</itunes:duration>
      <itunes:explicit>false</itunes:explicit>
    </item>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>DAYBREAK</title>
    <link>{APP_URL}</link>
    <atom:link href="{FEED_URL}" rel="self" type="application/rss+xml"/>
    <language>ja</language>
    <description>毎朝のニュースを約4分でお届けする個人用のPodcast。台本: Claude / 音声: AI合成</description>
    <itunes:author>DAYBREAK</itunes:author>
    <itunes:image href="{ARTWORK_URL}"/>
    <image><url>{ARTWORK_URL}</url><title>DAYBREAK</title><link>{APP_URL}</link></image>
    <itunes:category text="News"><itunes:category text="Daily News"/></itunes:category>
    <itunes:explicit>false</itunes:explicit>
    <itunes:type>episodic</itunes:type>
    <itunes:block>Yes</itunes:block>
    <lastBuildDate>{format_datetime(now.astimezone(JST))}</lastBuildDate>
{chr(10).join(items)}
  </channel>
</rss>
"""


# ── GitHub Release ──────────────────────────────────────────
def _gh(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args, "-R", REPO], capture_output=True, text=True, check=check)


def upload_release(mp3: Path, keep_names: set[str]) -> None:
    """Release「podcast」に MP3 を置き、一覧にないものは消す。"""
    if _gh("release", "view", RELEASE_TAG, check=False).returncode != 0:
        _gh("release", "create", RELEASE_TAG, "--title", "DAYBREAK Podcast",
            "--notes", "毎朝の Podcast の音声置き場(podcast.py が自動で更新。最新14日分だけ残す)", "--latest=false")
    _gh("release", "upload", RELEASE_TAG, str(mp3), "--clobber")
    assets = json.loads(_gh("release", "view", RELEASE_TAG, "--json", "assets").stdout).get("assets") or []
    for a in assets:
        if a.get("name", "").startswith("daybreak-") and a["name"] not in keep_names:
            _gh("release", "delete-asset", RELEASE_TAG, a["name"], "-y", check=False)
            print(f"  🗑 古い音声を削除: {a['name']}")


# ── 実行 ────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="DAYBREAK の毎朝の Podcast")
    ap.add_argument("--force", action="store_true", help="作成済みでも作り直す")
    ap.add_argument("--script-only", action="store_true", help="台本だけ作って表示する")
    ap.add_argument("--no-upload", action="store_true", help="Release とフィードを更新しない")
    args = ap.parse_args(argv)

    news = json.loads(NEWS_PATH.read_text(encoding="utf-8"))
    if not news.get("date") or not news.get("categories"):
        print("🎙 ニュースがないため Podcast は作りません")
        return 0
    episodes = load_episodes()
    if not args.force and not args.script_only and any(e["date"] == news["date"] for e in episodes):
        print(f"🎙 {news['date']} の Podcast は作成済みです(作り直すときは --force)")
        return 0
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key and not args.script_only:
        print("🎙 OPENAI_API_KEY が未設定のため Podcast は作りません")
        return 0

    print(f"🎙 {news['date']} の台本を作成中...")
    script, source = write_script(news)
    print(f"  {len(script)}字({source})")
    if args.script_only:
        print("\n" + script)
        return 0

    chunks = split_chunks(script)
    print(f"🔊 音声を合成中({len(chunks)}分割・{TTS_VOICE})...")
    parts = [synthesize(c, api_key) for c in chunks]
    out = Path(tempfile.gettempdir()) / asset_name(news["date"])
    duration = join_mp3(parts, out)
    size = out.stat().st_size
    print(f"  {duration:.0f}秒 / {size / 1e6:.1f}MB → {out}")
    if args.no_upload:
        return 0

    now = datetime.now(JST)
    episodes = merge_episodes(episodes, make_episode(news, script, size, duration, source, now))
    print("☁️ Release に保存中...")
    upload_release(out, {asset_name(e["date"]) for e in episodes})
    save_episodes(episodes)
    FEED_PATH.write_text(build_feed(episodes, now), encoding="utf-8")
    print(f"✅ 公開しました: {asset_url(news['date'])}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except PodcastError as e:
        print(f"❌ {e}")
        sys.exit(1)
