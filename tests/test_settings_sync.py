"""settings_sync.py のユニットテスト(ネットワーク・APIキー不要)

実行: python -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import news_fetcher as nf  # noqa: E402
import settings_sync as ss  # noqa: E402
from test_news_fetcher import cat_page  # noqa: E402

PID_A = "425ac7c3-d2da-8123-a87e-ffd8385a3401"
PID_B = "425ac7c3-d2da-8123-a87e-ffd8385a3402"
NOW = datetime(2026, 11, 28, 20, 0, tzinfo=nf.JST)


def pages():
    return [
        cat_page("テクノロジー・AI", key="tech", order=1, page_id=PID_A, feeds="https://a.jp/rss"),
        cat_page("F1", key="f1", order=2, enabled=False, page_id=PID_B, emoji="🏎️"),
    ]


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class CleanFieldsTest(unittest.TestCase):
    def test_valid_update(self):
        out = ss.clean_fields({"label": " 将棋 ", "enabled": True, "order": 3, "language": "ja",
                               "feeds": ["https://a.jp/rss", "https://a.jp/rss"], "color": "pink"}, creating=False)
        self.assertEqual(out, {"label": "将棋", "enabled": True, "order": 3, "language": "ja",
                               "feeds": ["https://a.jp/rss"], "color": "pink"})

    def test_rejects_bad_values(self):
        bad = [
            {"label": ""}, {"label": "x" * 41}, {"enabled": "yes"}, {"order": True}, {"order": "1"},
            {"feeds": ["javascript:alert(1)"]}, {"language": "fr"}, {"color": "black"},
            {"emoji": "<script>"}, {"unknown": 1}, {"key": "tech"},  # key は更新では不可
        ]
        for fields in bad:
            with self.subTest(fields=fields), self.assertRaises(ss.ChangeError):
                ss.clean_fields(fields, creating=False)

    def test_create_requires_label_and_source(self):
        with self.assertRaises(ss.ChangeError):
            ss.clean_fields({"query": "x"}, creating=True)
        with self.assertRaises(ss.ChangeError):
            ss.clean_fields({"label": "将棋", "query": "", "feeds": []}, creating=True)
        self.assertEqual(ss.clean_fields({"label": "将棋", "feeds": ["https://s.jp/feed"], "key": "Shogi"},
                                         creating=True)["key"], "shogi")


class ParseAndCheckTest(unittest.TestCase):
    def test_empty_means_export_only(self):
        self.assertEqual(ss.parse_changes(""), (None, []))
        self.assertEqual(ss.parse_changes('{"request_id": "r1"}'), ("r1", []))

    def test_bad_json_and_too_many(self):
        with self.assertRaises(ss.ChangeError):
            ss.parse_changes("{")
        with self.assertRaises(ss.ChangeError):
            ss.parse_changes(json.dumps({"ops": [{}] * (ss.MAX_OPS + 1)}))

    def test_only_rows_of_the_db_can_be_touched(self):
        known = {ss.norm_id(PID_A)}
        self.assertEqual(ss.check_op({"op": "archive", "id": PID_A}, known)["id"], ss.norm_id(PID_A))
        with self.assertRaises(ss.ChangeError):
            ss.check_op({"op": "archive", "id": "ffffffff-ffff-ffff-ffff-ffffffffffff"}, known)
        with self.assertRaises(ss.ChangeError):
            ss.check_op({"op": "update", "id": PID_A, "fields": {}}, known)
        with self.assertRaises(ss.ChangeError):
            ss.check_op({"op": "drop_database"}, known)


class PayloadTest(unittest.TestCase):
    def test_properties_and_icon(self):
        p = ss.notion_payload({"label": "将棋", "enabled": False, "order": 5, "query": "",
                               "feeds": ["https://a.jp/1", "https://a.jp/2"], "language": "ja",
                               "color": "red", "emoji": "♟️", "key": "shogi"})
        props = p["properties"]
        self.assertEqual(props["Label"]["title"][0]["text"]["content"], "将棋")
        self.assertEqual(props["Enabled"], {"checkbox": False})
        self.assertEqual(props["Order"], {"number": 5})
        self.assertEqual(props["Query"], {"rich_text": []})
        self.assertEqual(props["Feeds"]["rich_text"][0]["text"]["content"], "https://a.jp/1\nhttps://a.jp/2")
        self.assertEqual(props["Language"], {"select": {"name": "ja"}})
        self.assertEqual(p["icon"], {"type": "emoji", "emoji": "♟️"})
        self.assertIsNone(ss.notion_payload({"emoji": ""})["icon"])

    def test_payload_roundtrips_through_fetcher_parser(self):
        """書いた内容を news_fetcher が同じように読めること。"""
        p = ss.notion_payload({"label": "将棋", "enabled": True, "order": 1, "query": "shogi",
                               "feeds": ["https://a.jp/1"], "language": "en", "color": "red", "key": "shogi"})
        for prop in p["properties"].values():  # API の返り値に寄せる
            prop["type"] = next(iter(prop))
            for k in ("title", "rich_text"):
                for t in prop.get(k, []):
                    t["plain_text"] = t["text"]["content"]
        page = {"id": PID_A, "icon": None, "properties": p["properties"]}
        topic, warn = nf.parse_category_page(page)
        self.assertIsNone(warn)
        self.assertEqual((topic["id"], topic["label"], topic["feeds"], topic["color"]),
                         ("shogi", "将棋", ["https://a.jp/1"], "red_background"))


class ApplyTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"NOTION_TOKEN": "x"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_apply_continues_after_failure(self):
        ops = [
            {"op": "update", "id": PID_B, "fields": {"enabled": True}},
            {"op": "archive", "id": "deadbeef"},                         # 設定DBにない
            {"op": "create", "fields": {"label": "将棋", "feeds": ["https://s.jp/feed"], "emoji": ""}},
            {"op": "update", "id": PID_A, "fields": {"emoji": "🤖"}},
        ]
        calls = []

        def fake_patch(url, headers, json, timeout):
            calls.append(("patch", url, json))
            return Resp(400, {"message": "bad emoji"}) if "icon" in json else Resp(200)

        def fake_post(url, headers, json, timeout):
            calls.append(("post", url, json))
            return Resp(200, {"id": "new"})

        with mock.patch.object(ss.requests, "patch", side_effect=fake_patch), \
             mock.patch.object(ss.requests, "post", side_effect=fake_post):
            applied, errors = ss.apply_changes(ops, pages())
        self.assertEqual(applied, 2)
        self.assertEqual(len(errors), 2)
        self.assertIn("bad emoji", errors[1])
        post = [c for c in calls if c[0] == "post"][0]
        self.assertEqual(post[2]["parent"], {"database_id": nf.CATEGORIES_DB_ID})
        self.assertNotIn("icon", post[2])  # 空の絵文字は送らない
        self.assertTrue(calls[0][1].endswith(ss.norm_id(PID_B)))

    def test_main_writes_settings_json_with_result(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "settings.json"
            changes = json.dumps({"request_id": "req-1", "ops": [{"op": "update", "id": PID_B, "fields": {"order": 9}}]})
            with mock.patch.object(ss, "SETTINGS_JSON_PATH", out), \
                 mock.patch.object(nf, "fetch_category_pages", return_value=pages()), \
                 mock.patch.object(ss.requests, "patch", return_value=Resp(200)), \
                 mock.patch.dict(os.environ, {"DAYBREAK_CHANGES": changes}):
                code = ss.main([])
            data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(data["last_request"], {"id": "req-1", "applied": 1, "errors": []})
        self.assertEqual([c["label"] for c in data["categories"]], ["テクノロジー・AI", "F1"])
        self.assertEqual(data["categories"][1]["enabled"], False)  # オフの行も書き出す
        self.assertEqual(data["categories"][0]["feeds"], ["https://a.jp/rss"])
        self.assertEqual(data["max_enabled"], nf.MAX_CATEGORIES)

    def test_bad_request_still_reports_back(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "settings.json"
            changes = json.dumps({"request_id": "req-2", "ops": "nope"})
            with mock.patch.object(ss, "SETTINGS_JSON_PATH", out), \
                 mock.patch.object(nf, "fetch_category_pages", return_value=pages()), \
                 mock.patch.dict(os.environ, {"DAYBREAK_CHANGES": changes}):
                code = ss.main([])
            data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(code, 2)
        self.assertEqual(data["last_request"]["id"], "req-2")
        self.assertEqual(len(data["last_request"]["errors"]), 1)


if __name__ == "__main__":
    unittest.main()
