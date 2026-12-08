"""
DAYBREAK P5: アプリの設定画面 ⇄ Notion のカテゴリ設定DB

アプリ(GitHub Pages)はブラウザから Notion を直接呼べないため、
「DAYBREAK Settings」ワークフローを起動し、このスクリプトが設定DBを更新する。
最後に設定DBの全行(オフの行も含む)を docs/settings.json に書き出し、アプリはそれを表示する。

使い方:
  python settings_sync.py                     # 設定DBを読んで docs/settings.json を書き出すだけ
  DAYBREAK_CHANGES='{...}' python settings_sync.py   # 変更を反映してから書き出す
  python settings_sync.py --changes-file x.json      # 同上(手元での確認用)

変更の形式(アプリが送る JSON):
  {
    "request_id": "任意の文字列(アプリが反映完了を確認するために使う)",
    "ops": [
      {"op": "update",  "id": "<ページID>", "fields": {"enabled": false, "order": 3}},
      {"op": "create",  "fields": {"label": "将棋", "query": "", "feeds": ["https://..."], ...}},
      {"op": "archive", "id": "<ページID>"}     # Notion のゴミ箱へ(30日以内なら復元可)
    ]
  }
  fields に使える項目: label, enabled, order, emoji, query, feeds, language, color, key(create のみ)

P7 の通知用の op(Notion には触らず data/push_subscriptions.json を更新する):
      {"op": "push_subscribe",   "subscription": {PushSubscription の JSON}, "label": "iPhone"}
      {"op": "push_unsubscribe", "id": "<端末ID>"}
      {"op": "push_test",        "id": "<端末ID>"}     # その端末にテスト通知を送る
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

import requests

import news_fetcher as nf
import push_notify as pn

SETTINGS_JSON_PATH = nf.BASE_DIR / "docs" / "settings.json"
MAX_OPS = 40
MAX_LABEL = 40
MAX_QUERY = 300
MAX_FEEDS = 10
MAX_URL = 500
LANGUAGES = {"en", "ja"}
FIELDS = {"label", "enabled", "order", "emoji", "query", "feeds", "language", "color", "key"}


class ChangeError(ValueError):
    """送られてきた変更が不正なとき。"""


# ── 入力の検証 ──────────────────────────────────────────
def norm_id(page_id) -> str:
    return re.sub(r"[^0-9a-f]", "", str(page_id or "").lower())


def clean_fields(fields, creating: bool) -> dict:
    """fields を検証して、Notion に書いてよい値だけにする。"""
    if not isinstance(fields, dict):
        raise ChangeError("fields がオブジェクトではありません")
    unknown = set(fields) - FIELDS
    if unknown:
        raise ChangeError(f"未対応の項目: {', '.join(sorted(unknown))}")
    out: dict = {}

    if "label" in fields:
        label = str(fields["label"] or "").strip()
        if not label:
            raise ChangeError("カテゴリ名が空です")
        if len(label) > MAX_LABEL:
            raise ChangeError(f"カテゴリ名は{MAX_LABEL}文字以内にしてください")
        out["label"] = label
    if "enabled" in fields:
        if not isinstance(fields["enabled"], bool):
            raise ChangeError("enabled は true/false で指定してください")
        out["enabled"] = fields["enabled"]
    if "order" in fields:
        order = fields["order"]
        if isinstance(order, bool) or not isinstance(order, (int, float)) or not -1e6 < order < 1e6:
            raise ChangeError("order は数値で指定してください")
        out["order"] = order
    if "emoji" in fields:
        emoji = str(fields["emoji"] or "").strip()
        if len(emoji) > 16 or re.search(r"[\w\s<>]", emoji):
            raise ChangeError("絵文字が不正です")
        out["emoji"] = emoji  # 空ならアイコンを外す
    if "query" in fields:
        query = str(fields["query"] or "").strip()
        if len(query) > MAX_QUERY:
            raise ChangeError(f"検索語は{MAX_QUERY}文字以内にしてください")
        out["query"] = query
    if "feeds" in fields:
        feeds = fields["feeds"]
        if isinstance(feeds, str):
            feeds = [feeds]
        if not isinstance(feeds, list):
            raise ChangeError("feeds は URL の配列で指定してください")
        valid, invalid = nf.parse_feeds("\n".join(str(f) for f in feeds))
        if invalid:
            raise ChangeError(f"URL ではない RSS: {', '.join(invalid[:3])}")
        if len(valid) > MAX_FEEDS or any(len(u) > MAX_URL for u in valid):
            raise ChangeError(f"RSS は{MAX_FEEDS}本・1本{MAX_URL}文字までです")
        out["feeds"] = valid
    if "language" in fields:
        if fields["language"] not in LANGUAGES:
            raise ChangeError("language は en か ja です")
        out["language"] = fields["language"]
    if "color" in fields:
        if fields["color"] not in nf.NOTION_COLORS:
            raise ChangeError("color が不正です")
        out["color"] = fields["color"]
    if "key" in fields:
        if not creating:
            raise ChangeError("Key は作成時しか指定できません(Notion 側の識別子が変わるため)")
        key = str(fields["key"] or "").strip().lower()
        if key and not nf.KEY_PATTERN.match(key):
            raise ChangeError("Key は英小文字・数字・-・_ で32文字以内です")
        if key:
            out["key"] = key

    if creating:
        if "label" not in out:
            raise ChangeError("新しいカテゴリに名前がありません")
        if not out.get("query") and not out.get("feeds"):
            raise ChangeError(f"「{out['label']}」は検索語か RSS のどちらかが必要です")
    return out


def parse_changes(raw: str | None) -> tuple[str | None, list[dict]]:
    """(request_id, ops) を返す。空なら (None, [])。"""
    if not raw or not raw.strip():
        return None, []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ChangeError(f"JSON として読めません: {e}") from e
    if not isinstance(data, dict):
        raise ChangeError("変更はオブジェクトで送ってください")
    request_id = data.get("request_id")
    if request_id is not None:
        request_id = str(request_id)[:64]
    ops = data.get("ops") or []
    if not isinstance(ops, list):
        raise ChangeError("ops は配列で送ってください")
    if len(ops) > MAX_OPS:
        raise ChangeError(f"一度に送れる変更は{MAX_OPS}件までです")
    return request_id, ops


def check_op(op, known_ids: set[str]) -> dict:
    """1件の変更を検証し、正規化して返す。"""
    if not isinstance(op, dict):
        raise ChangeError("変更の形式が不正です")
    kind = op.get("op")
    if kind == "create":
        return {"op": "create", "fields": clean_fields(op.get("fields"), creating=True)}
    if kind in ("update", "archive"):
        pid = norm_id(op.get("id"))
        # 設定DBの行だけ触れる(他のページIDを送られても書き換えない)
        if pid not in known_ids:
            raise ChangeError("設定DBにない行が指定されました(他の端末で削除された可能性があります)")
        if kind == "archive":
            return {"op": "archive", "id": pid}
        fields = clean_fields(op.get("fields"), creating=False)
        if not fields:
            raise ChangeError("変更する項目がありません")
        return {"op": "update", "id": pid, "fields": fields}
    raise ChangeError(f"未対応の操作: {kind}")


# ── Notion への書き込み ─────────────────────────────────
def _rt(value: str) -> dict:
    return {"rich_text": [{"type": "text", "text": {"content": value}}] if value else []}


def notion_payload(fields: dict) -> dict:
    """検証済み fields を Notion API の properties / icon に変換する。"""
    props: dict = {}
    if "label" in fields:
        props["Label"] = {"title": [{"type": "text", "text": {"content": fields["label"]}}]}
    if "enabled" in fields:
        props["Enabled"] = {"checkbox": fields["enabled"]}
    if "order" in fields:
        props["Order"] = {"number": fields["order"]}
    if "key" in fields:
        props["Key"] = _rt(fields["key"])
    if "query" in fields:
        props["Query"] = _rt(fields["query"])
    if "feeds" in fields:
        props["Feeds"] = _rt("\n".join(fields["feeds"]))
    if "language" in fields:
        props["Language"] = {"select": {"name": fields["language"]}}
    if "color" in fields:
        props["Color"] = {"select": {"name": fields["color"]}}
    payload: dict = {}
    if props:
        payload["properties"] = props
    if "emoji" in fields:
        payload["icon"] = {"type": "emoji", "emoji": fields["emoji"]} if fields["emoji"] else None
    return payload


def _notion_error(resp: requests.Response) -> str:
    try:
        msg = resp.json().get("message")
    except ValueError:
        msg = None
    return f"Notion {resp.status_code}: {msg or resp.text[:200]}"


def apply_op(op: dict) -> None:
    """1件を Notion に反映する。失敗したら ChangeError。"""
    headers = nf.notion_headers()
    if op["op"] == "create":
        payload = notion_payload(op["fields"])
        payload["parent"] = {"database_id": nf.CATEGORIES_DB_ID}
        if payload.get("icon") is None:
            payload.pop("icon", None)
        resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=payload, timeout=30)
    elif op["op"] == "update":
        resp = requests.patch(f"https://api.notion.com/v1/pages/{op['id']}", headers=headers,
                              json=notion_payload(op["fields"]), timeout=30)
    else:  # archive
        resp = requests.patch(f"https://api.notion.com/v1/pages/{op['id']}", headers=headers,
                              json={"archived": True}, timeout=30)
    if not resp.ok:
        raise ChangeError(_notion_error(resp))


def describe(op: dict, labels: dict[str, str]) -> str:
    if op["op"] == "create":
        return f"追加「{op['fields']['label']}」"
    name = labels.get(op["id"], op["id"][:8])
    return f"{'削除' if op['op'] == 'archive' else '更新'}「{name}」"


def apply_changes(ops: list, pages: list[dict]) -> tuple[int, list[str]]:
    """変更を順に反映する。1件失敗しても残りは続ける。(成功件数, エラー一覧)"""
    known = {norm_id(p.get("id")): p for p in pages if not (p.get("archived") or p.get("in_trash"))}
    labels = {pid: nf._plain_text((p.get("properties") or {}).get("Label")) for pid, p in known.items()}
    applied, errors = 0, []
    for i, raw in enumerate(ops, 1):
        try:
            op = check_op(raw, set(known))
        except ChangeError as e:
            errors.append(f"{i}件目: {e}")
            continue
        try:
            apply_op(op)
            applied += 1
            print(f"  ✓ {describe(op, labels)}")
        except (ChangeError, requests.RequestException) as e:
            errors.append(f"{describe(op, labels)}: {e}")
    return applied, errors


# ── 通知(P7) ───────────────────────────────────────────
PUSH_OPS = {"push_subscribe", "push_unsubscribe", "push_test"}


def is_push_op(raw) -> bool:
    return isinstance(raw, dict) and raw.get("op") in PUSH_OPS


def apply_push_ops(ops: list, today) -> tuple[int, list[str]]:
    """通知の登録・解除・テスト送信。変更があれば data/push_subscriptions.json を書き直す。"""
    subs = pn.load_subscriptions()
    before = json.dumps(subs, sort_keys=True)
    applied, errors = 0, []
    for raw in ops:
        kind = raw.get("op")
        try:
            if kind == "push_subscribe":
                subs = pn.add_subscription(subs, raw.get("subscription"), raw.get("label"), today)
                print(f"  ✓ 通知の登録「{subs[0]['label']}」({subs[0]['id']})")
            elif kind == "push_unsubscribe":
                n = len(subs)
                subs = pn.remove_subscription(subs, raw.get("id"))
                print(f"  ✓ 通知の解除({raw.get('id')}){'' if len(subs) < n else ' ※登録なし'}")
            else:  # push_test
                target = [s for s in subs if s.get("id") == str(raw.get("id") or "")]
                if not target:
                    raise pn.PushError("この端末は通知に登録されていません")
                result = pn.send_one(target[0], pn.test_message())
                if result == "gone":
                    subs = pn.remove_subscription(subs, target[0]["id"])
                    raise pn.PushError("購読が切れていました。通知をオンにし直してください")
                if result != "ok":
                    raise pn.PushError(f"テスト通知を送れませんでした({result})")
                print(f"  ✓ テスト通知を送信({target[0]['label']})")
            applied += 1
        except pn.PushError as e:
            errors.append(f"通知: {e}")
    if json.dumps(subs, sort_keys=True) != before:
        pn.save_subscriptions(subs)
    return applied, errors


def push_info() -> dict:
    """アプリが通知の設定に使う情報(公開鍵と登録端末。endpoint や鍵は載せない)。"""
    try:
        key = pn.public_key()
        problem = None if key else "VAPID_PRIVATE_KEY が未設定です"
    except pn.PushError as e:
        key, problem = None, str(e)
    return {"public_key": key, "problem": problem, "devices": pn.devices_summary(pn.load_subscriptions())}


# ── settings.json ─────────────────────────────────────
def row_from_page(page: dict) -> dict:
    props = page.get("properties") or {}
    icon = page.get("icon") or {}
    feeds, _ = nf.parse_feeds(nf._plain_text(props.get("Feeds")))
    order = (props.get("Order") or {}).get("number")
    color = ((props.get("Color") or {}).get("select") or {}).get("name") or "gray"
    return {
        "id": norm_id(page.get("id")),
        "key": nf._plain_text(props.get("Key")).lower(),
        "label": nf._plain_text(props.get("Label")),
        "emoji": icon.get("emoji") if icon.get("type") == "emoji" else "",
        "enabled": bool((props.get("Enabled") or {}).get("checkbox")),
        "order": order if isinstance(order, (int, float)) else None,
        "query": nf._plain_text(props.get("Query")),
        "feeds": feeds,
        "language": ((props.get("Language") or {}).get("select") or {}).get("name") or "en",
        "color": color if color in nf.NOTION_COLORS else "gray",
        "url": page.get("url") or "",
    }


def build_settings_json(pages: list[dict], request: dict | None, now) -> dict:
    rows = [row_from_page(p) for p in pages if not (p.get("archived") or p.get("in_trash"))]
    rows.sort(key=lambda r: (r["order"] if r["order"] is not None else 999, r["label"]))
    _, warnings = nf.topics_from_pages(pages)  # 配信時と同じ判定で注意点を出す
    return {
        "app": "DAYBREAK",
        "schema_version": 1,
        "updated_at": now.isoformat(timespec="seconds"),
        "max_enabled": nf.MAX_CATEGORIES,
        "notion_db_url": "https://www.notion.so/" + norm_id(nf.CATEGORIES_DB_ID),
        "categories": rows,
        "warnings": warnings,
        "last_request": request,
        "push": push_info(),
    }


# ── メイン ──────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DAYBREAK 設定DBの更新と書き出し")
    parser.add_argument("--changes-file", type=Path, help="変更 JSON のファイル(未指定なら環境変数 DAYBREAK_CHANGES)")
    args = parser.parse_args(argv)
    raw = args.changes_file.read_text(encoding="utf-8") if args.changes_file else os.environ.get("DAYBREAK_CHANGES")

    if not os.environ.get("NOTION_TOKEN"):
        print("❌ NOTION_TOKEN がありません")
        return 1

    try:
        request_id, ops = parse_changes(raw)
    except ChangeError as e:
        print(f"❌ 変更を読めません: {e}")
        request_id, ops = None, []
        try:  # request_id だけでも拾えれば、アプリに失敗を返せる
            request_id = str(json.loads(raw).get("request_id"))[:64]
        except (ValueError, AttributeError, TypeError):
            pass
        bad_request = str(e)
    else:
        bad_request = None

    print("🗂 設定DBを読み込み中...")
    pages = nf.fetch_category_pages()

    applied, errors = 0, ([bad_request] if bad_request else [])
    push_ops = [op for op in ops if is_push_op(op)]
    ops = [op for op in ops if not is_push_op(op)]
    if push_ops:
        print(f"🔔 通知の変更 {len(push_ops)}件...")
        p_applied, p_errors = apply_push_ops(push_ops, nf.now_jst().date())
        applied += p_applied
        errors += p_errors
    if ops:
        print(f"✏️ {len(ops)}件の変更を反映中...")
        applied, op_errors = apply_changes(ops, pages)
        errors += op_errors
        pages = nf.fetch_category_pages()  # 反映後の状態を読み直す

    request = None
    if request_id:
        request = {"id": request_id, "applied": applied, "errors": errors}
    data = build_settings_json(pages, request, nf.now_jst())
    nf.write_json(SETTINGS_JSON_PATH, data)
    enabled = sum(1 for r in data["categories"] if r["enabled"])
    print(f"✅ {SETTINGS_JSON_PATH.name} を更新({len(data['categories'])}行、有効{enabled}件)")
    for w in data["warnings"]:
        print(f"  ⚠ {w}")
    for e in errors:
        print(f"  ❌ {e}")
    # 一部でも失敗したらワークフローを失敗表示にする(settings.json は書き出してからコミットされる)
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
