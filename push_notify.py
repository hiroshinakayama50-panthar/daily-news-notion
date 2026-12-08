"""
DAYBREAK P7: 配信完了の Web Push 通知

- 秘密鍵(VAPID)は GitHub Secret「VAPID_PRIVATE_KEY」(PEM)にだけ置く。公開鍵はそこから計算する
- 端末の購読情報は data/push_subscriptions.json に保存する(アプリの設定画面 → Settings ワークフロー経由)
  購読情報だけでは通知を送れない(送るには秘密鍵が必要)ため、公開リポジトリに置いてよい
- 毎朝の配信後に `python push_notify.py send` で、各カテゴリのトップ見出しを通知する

使い方:
  python push_notify.py send            # docs/news.json の内容を全端末へ通知
  python push_notify.py send --wait-pages 240   # GitHub Pages に今日の news.json が出るまで待ってから通知
  python push_notify.py public-key      # 公開鍵を表示(確認用)
"""

import argparse
import base64
import hashlib
import json
import os
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent
SUBS_PATH = BASE_DIR / "data" / "push_subscriptions.json"
NEWS_PATH = BASE_DIR / "docs" / "news.json"
APP_URL = "https://hiroshinakayama50-panthar.github.io/daily-news-notion/"
VAPID_SUB = "https://hiroshinakayama50-panthar.github.io"  # 連絡先(RFC 8292: mailto: か https: のURL。パスは付けられない)
MAX_SUBSCRIPTIONS = 5
MAX_LABEL = 30
TTL_SECONDS = 12 * 60 * 60  # 端末がオフラインでも12時間は届け直す
# 通知の送り先として認める配信サービス(それ以外の URL には送らない)
PUSH_HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com")
PUSH_HOST_SUFFIXES = (".push.apple.com", ".notify.windows.com")
WEEKDAYS = "月火水木金土日"


class PushError(ValueError):
    """購読情報が不正、または送信の準備ができていないとき。"""


# ── 鍵 ──────────────────────────────────────────────
def _private_pem() -> bytes | None:
    pem = (os.environ.get("VAPID_PRIVATE_KEY") or "").strip()
    return pem.encode() if pem else None


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def public_key() -> str | None:
    """秘密鍵(PEM)からアプリが使う公開鍵(base64url の非圧縮点)を計算する。未設定なら None。"""
    pem = _private_pem()
    if not pem:
        return None
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except (ValueError, TypeError) as e:
        raise PushError(f"VAPID_PRIVATE_KEY を読めません: {e}") from e
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise PushError("VAPID_PRIVATE_KEY は P-256(prime256v1)の鍵にしてください")
    raw = key.public_key().public_bytes(serialization.Encoding.X962,
                                        serialization.PublicFormat.UncompressedPoint)
    return _b64url(raw)


def _vapid():
    from py_vapid import Vapid

    pem = _private_pem()
    if not pem:
        raise PushError("VAPID_PRIVATE_KEY が設定されていません")
    return Vapid.from_pem(pem)


# ── 購読情報 ──────────────────────────────────────────
def sub_id(endpoint: str) -> str:
    """端末を見分けるための短い ID(アプリ側も同じ計算をする)。"""
    return hashlib.sha256(endpoint.encode()).hexdigest()[:12]


def _allowed_host(host: str) -> bool:
    return host in PUSH_HOSTS or host.endswith(PUSH_HOST_SUFFIXES)


def clean_subscription(sub) -> dict:
    """アプリから届いた PushSubscription を検証して、保存してよい形にする。"""
    if not isinstance(sub, dict):
        raise PushError("subscription がオブジェクトではありません")
    endpoint = str(sub.get("endpoint") or "")
    url = urlparse(endpoint)
    if url.scheme != "https" or not url.hostname or len(endpoint) > 1000:
        raise PushError("endpoint が https の URL ではありません")
    if not _allowed_host(url.hostname):
        raise PushError(f"対応していない通知サービスです: {url.hostname}")
    keys = sub.get("keys") or {}
    p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
    for name, value, size in (("p256dh", p256dh, 65), ("auth", auth, 16)):
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except (ValueError, TypeError):
            raw = b""
        if len(raw) != size:
            raise PushError(f"keys.{name} の形式が正しくありません")
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


def load_subscriptions(path: Path = SUBS_PATH) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    subs = data.get("subscriptions") if isinstance(data, dict) else None
    return [s for s in subs if isinstance(s, dict) and s.get("endpoint")] if isinstance(subs, list) else []


def save_subscriptions(subs: list[dict], path: Path = SUBS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"note": "DAYBREAK の通知の送り先。送信には VAPID の秘密鍵が必要なため、ここだけでは通知は送れない。",
            "subscriptions": subs}
    path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def add_subscription(subs: list[dict], sub, label, today: date) -> list[dict]:
    """同じ端末なら置き換え、新しい端末なら先頭に追加(最大 MAX_SUBSCRIPTIONS 台、古いものから外す)。"""
    clean = clean_subscription(sub)
    label = str(label or "").strip()[:MAX_LABEL] or "端末"
    entry = {"id": sub_id(clean["endpoint"]), "label": label, "added": today.isoformat(), **clean}
    rest = [s for s in subs if s.get("endpoint") != clean["endpoint"]]
    return [entry] + rest[: MAX_SUBSCRIPTIONS - 1]


def remove_subscription(subs: list[dict], target_id: str) -> list[dict]:
    target_id = str(target_id or "")
    return [s for s in subs if s.get("id") != target_id and sub_id(s["endpoint"]) != target_id]


def devices_summary(subs: list[dict]) -> list[dict]:
    """settings.json に載せる情報(endpoint や鍵は載せない)。"""
    return [{"id": s.get("id") or sub_id(s["endpoint"]), "label": s.get("label") or "端末",
             "added": s.get("added") or ""} for s in subs]


# ── 通知の中身 ──────────────────────────────────────────
def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_message(news: dict) -> dict:
    """news.json から通知を作る: タイトル=日付、本文=カテゴリごとのトップ見出し。"""
    d = str(news.get("date") or "")
    try:
        day = date.fromisoformat(d)
        title = f"☀️ DAYBREAK {day.month}/{day.day}({WEEKDAYS[day.weekday()]})"
    except ValueError:
        title = "☀️ DAYBREAK"
    lines, total = [], 0
    for c in news.get("categories") or []:
        items = c.get("items") or []
        total += len(items)
        head = (c.get("top") or {}).get("title") or (items[0].get("title") if items else "")
        if head:
            lines.append(f"{c.get('emoji') or '📰'} {_clip(head, 28)}")
    body = "\n".join(lines) if lines else "今日のニュースが届きました"
    return {
        "title": title,
        "body": body,
        "url": APP_URL,
        "tag": f"daybreak-{d or 'news'}",
        "count": total,
    }


def test_message() -> dict:
    return {"title": "☀️ DAYBREAK", "body": "通知の設定ができました。毎朝の配信が届いたらお知らせします。",
            "url": APP_URL, "tag": "daybreak-test"}


# ── 送信 ────────────────────────────────────────────────
def send_one(sub: dict, message: dict, vapid=None) -> str:
    """1台へ送る。戻り値: "ok" / "gone"(購読切れ・削除してよい) / "error: ..."。"""
    from pywebpush import WebPushException, webpush

    try:
        webpush({"endpoint": sub["endpoint"], "keys": sub["keys"]},
                data=json.dumps(message, ensure_ascii=False),
                vapid_private_key=vapid or _vapid(),
                vapid_claims={"sub": VAPID_SUB},
                ttl=TTL_SECONDS, timeout=20,
                headers={"Urgency": "normal", "Topic": "daybreak"})
        return "ok"
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        if status in (404, 410):
            return "gone"
        return f"error: {status or ''} {str(e)[:160]}".strip()
    except Exception as e:  # 通信エラーなど。配信そのものは止めない
        return f"error: {str(e)[:160]}"


def send_all(message: dict, subs: list[dict]) -> tuple[list[dict], dict]:
    """全端末へ送る。購読切れは外した一覧と、件数の集計を返す。"""
    vapid = _vapid()
    kept, stats = [], {"ok": 0, "gone": 0, "error": 0}
    for s in subs:
        result = send_one(s, message, vapid)
        name = s.get("label") or s.get("id")
        if result == "gone":
            stats["gone"] += 1
            print(f"  🗑 {name}: 購読が切れていたので外しました")
            continue
        kept.append(s)
        if result == "ok":
            stats["ok"] += 1
            print(f"  ✓ {name}")
        else:
            stats["error"] += 1
            print(f"  ⚠ {name}: {result}")
    return kept, stats


def wait_for_pages(news_date: str, timeout: int) -> bool:
    """通知を開いたときに古いニュースが出ないよう、Pages の news.json が今日の日付になるまで待つ。"""
    import time

    import requests

    deadline = time.monotonic() + timeout
    while True:
        try:
            r = requests.get(f"{APP_URL}news.json", params={"t": int(time.time())},
                             headers={"Cache-Control": "no-cache"}, timeout=15)
            if r.ok and r.json().get("date") == news_date:
                return True
        except (requests.RequestException, ValueError):
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(15)


def cmd_send(wait_pages: int = 0) -> int:
    subs = load_subscriptions()
    if not subs:
        print("🔕 通知の登録端末がないので送りません")
        return 0
    if not _private_pem():
        print("🔕 VAPID_PRIVATE_KEY が未設定のため送りません")
        return 0
    try:
        news = json.loads(NEWS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"⚠ news.json を読めません: {e}")
        return 0
    message = build_message(news)
    if wait_pages:
        print("⏳ GitHub Pages の反映を待っています...")
        if not wait_for_pages(str(news.get("date") or ""), wait_pages):
            print("  ⚠ 反映を確認できないまま通知します(開いたときに前日分が見えたら再読み込みしてください)")
    print(f"🔔 通知を送信中({len(subs)}台): {message['title']}")
    kept, stats = send_all(message, subs)
    if len(kept) != len(subs):
        save_subscriptions(kept)
    print(f"  → 成功 {stats['ok']} / 購読切れ {stats['gone']} / 失敗 {stats['error']}")
    return 0  # 通知の失敗で配信のワークフローを失敗扱いにはしない


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DAYBREAK の Web Push 通知")
    parser.add_argument("command", choices=["send", "public-key"])
    parser.add_argument("--wait-pages", type=int, default=0, metavar="秒",
                        help="send の前に Pages の news.json が今日の日付になるまで待つ(最大秒数)")
    args = parser.parse_args(argv)
    if args.command == "public-key":
        try:
            print(public_key() or "(VAPID_PRIVATE_KEY が未設定)")
        except PushError as e:
            print(f"❌ {e}")
            return 1
        return 0
    return cmd_send(args.wait_pages)


if __name__ == "__main__":
    sys.exit(main())
