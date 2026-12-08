"""push_notify.py と settings_sync の通知部分のユニットテスト(ネットワーク不要)

実行: python -m unittest discover -s tests -v
"""

import base64
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import push_notify as pn  # noqa: E402
import settings_sync as ss  # noqa: E402


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def make_sub(host="web.push.apple.com", n=1) -> dict:
    """本物と同じ形の購読情報(端末側の鍵も実際に生成する)。"""
    key = ec.generate_private_key(ec.SECP256R1())
    p256dh = key.public_key().public_bytes(serialization.Encoding.X962,
                                           serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": f"https://{host}/QGu{n}abc", "keys": {"p256dh": b64u(p256dh), "auth": b64u(os.urandom(16))}}


NEWS = {
    "date": "2026-12-08",
    "categories": [
        {"emoji": "🤖", "top": {"title": "ChatGPTforceが登場"}, "items": [{"title": "a"}, {"title": "b"}]},
        {"emoji": "💹", "top": {"title": "エヌビディア「重大欠陥」発覚、株価は4日続落で市場の警戒感が高まる"},
         "items": [{"title": "c"}]},
        {"emoji": "🏎️", "items": [{"title": "見出しだけのカテゴリ"}]},
        {"emoji": "🏔️", "items": []},
    ],
}


class KeyTest(unittest.TestCase):
    def test_public_key_from_pem(self):
        with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": make_pem()}):
            key = pn.public_key()
        raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
        self.assertEqual(len(raw), 65)
        self.assertEqual(raw[0], 4)  # 非圧縮点

    def test_missing_and_broken(self):
        with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": ""}):
            self.assertIsNone(pn.public_key())
        with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": "not a key"}):
            with self.assertRaises(pn.PushError):
                pn.public_key()

    def test_wrong_curve_rejected(self):
        pem = ec.generate_private_key(ec.SECP384R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": pem}):
            with self.assertRaises(pn.PushError):
                pn.public_key()

    def test_request_is_built_with_pem(self):
        """PEM の鍵で暗号化と VAPID 署名まで通ること(送信はしない)。"""
        from pywebpush import webpush

        # curl=True は作業フォルダに encrypted.data を書くので、一時フォルダで実行する
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": make_pem()}):
            cwd = os.getcwd()
            os.chdir(d)
            try:
                curl = webpush(make_sub(), data=json.dumps(pn.test_message()), vapid_private_key=pn._vapid(),
                               vapid_claims={"sub": pn.VAPID_SUB}, ttl=60, curl=True)
            finally:
                os.chdir(cwd)
        self.assertIn("vapid t=", curl.lower())
        self.assertIn("web.push.apple.com", curl)


class SubscriptionTest(unittest.TestCase):
    def test_clean_accepts_apple_and_fcm(self):
        for host in ("web.push.apple.com", "fcm.googleapis.com", "wns2-par02p.notify.windows.com"):
            self.assertEqual(pn.clean_subscription(make_sub(host))["endpoint"].split("/")[2], host)

    def test_clean_rejects_bad(self):
        bad = [
            None,
            {"endpoint": "http://web.push.apple.com/x", "keys": make_sub()["keys"]},
            {"endpoint": "https://evil.example.com/x", "keys": make_sub()["keys"]},
            {"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": "abc", "auth": "def"}},
            {"endpoint": "https://web.push.apple.com/x"},
        ]
        for b in bad:
            with self.assertRaises(pn.PushError):
                pn.clean_subscription(b)

    def test_add_replace_limit_remove(self):
        today = date(2026, 12, 8)
        a = make_sub(n=1)
        subs = pn.add_subscription([], a, "iPhone", today)
        subs = pn.add_subscription(subs, a, "iPhone 新", today)  # 同じ端末は置き換え
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["label"], "iPhone 新")
        self.assertEqual(subs[0]["id"], pn.sub_id(a["endpoint"]))
        for i in range(2, 9):
            subs = pn.add_subscription(subs, make_sub(n=i), "", today)
        self.assertEqual(len(subs), pn.MAX_SUBSCRIPTIONS)
        self.assertEqual(subs[0]["label"], "端末")
        self.assertEqual(len(pn.remove_subscription(subs, subs[0]["id"])), pn.MAX_SUBSCRIPTIONS - 1)

    def test_summary_hides_secrets(self):
        subs = pn.add_subscription([], make_sub(), "iPhone", date(2026, 12, 8))
        text = json.dumps(pn.devices_summary(subs))
        self.assertNotIn("endpoint", text)
        self.assertNotIn("p256dh", text)

    def test_file_roundtrip_and_broken(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x" / "subs.json"
            self.assertEqual(pn.load_subscriptions(path), [])
            subs = pn.add_subscription([], make_sub(), "iPhone", date(2026, 12, 8))
            pn.save_subscriptions(subs, path)
            self.assertEqual(pn.load_subscriptions(path), subs)
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(pn.load_subscriptions(path), [])


class MessageTest(unittest.TestCase):
    def test_build_message(self):
        m = pn.build_message(NEWS)
        self.assertEqual(m["title"], "☀️ DAYBREAK 12/8(火)")
        lines = m["body"].split("\n")
        self.assertEqual(lines[0], "🤖 ChatGPTforceが登場")
        self.assertTrue(lines[1].endswith("…"))
        self.assertLessEqual(len(lines[1]), 30)
        self.assertEqual(lines[2], "🏎️ 見出しだけのカテゴリ")
        self.assertEqual(len(lines), 3)  # 記事のないカテゴリは出さない
        self.assertEqual(m["count"], 4)
        self.assertEqual(m["tag"], "daybreak-2026-12-08")

    def test_empty_news(self):
        m = pn.build_message({})
        self.assertEqual(m["title"], "☀️ DAYBREAK")
        self.assertTrue(m["body"])


class SendTest(unittest.TestCase):
    def test_gone_subscriptions_are_removed(self):
        subs = [pn.add_subscription([], make_sub(n=i), f"端末{i}", date(2026, 12, 8))[0] for i in range(3)]
        results = iter(["ok", "gone", "error: 500"])
        with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": make_pem()}), \
                mock.patch.object(pn, "send_one", side_effect=lambda *a, **k: next(results)):
            kept, stats = pn.send_all(pn.test_message(), subs)
        self.assertEqual([s["label"] for s in kept], ["端末0", "端末2"])
        self.assertEqual(stats, {"ok": 1, "gone": 1, "error": 1})

    def test_send_one_maps_status(self):
        from pywebpush import WebPushException

        for status, expected in ((410, "gone"), (404, "gone"), (403, "error")):
            resp = mock.Mock(status_code=status)
            with mock.patch("pywebpush.webpush", side_effect=WebPushException("x", response=resp)):
                self.assertTrue(pn.send_one(make_sub(), {}, vapid=object()).startswith(expected))

    def test_cmd_send_skips_without_key_or_devices(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(pn, "SUBS_PATH", Path(d) / "subs.json"), \
                mock.patch.object(pn, "send_all") as send_all:
            self.assertEqual(pn.cmd_send(), 0)  # 端末なし
            pn.save_subscriptions(pn.add_subscription([], make_sub(), "iPhone", date(2026, 12, 8)), pn.SUBS_PATH)
            with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": ""}):
                self.assertEqual(pn.cmd_send(), 0)  # 鍵なし
            send_all.assert_not_called()


class SettingsPushOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(pn, "SUBS_PATH", Path(self.tmp.name) / "subs.json")
        self.patch.start()
        # load/save の既定引数は定義時に固定されるので、関数ごと差し替える
        self.p2 = mock.patch.object(pn, "load_subscriptions", lambda path=None: _load(pn.SUBS_PATH))
        self.p3 = mock.patch.object(pn, "save_subscriptions", lambda subs, path=None: _save(subs, pn.SUBS_PATH))
        self.p2.start()
        self.p3.start()

    def tearDown(self):
        mock.patch.stopall()
        self.tmp.cleanup()

    def test_subscribe_test_unsubscribe(self):
        today = date(2026, 12, 8)
        sub = make_sub()
        applied, errors = ss.apply_push_ops([{"op": "push_subscribe", "subscription": sub, "label": "iPhone"}], today)
        self.assertEqual((applied, errors), (1, []))
        sid = pn.sub_id(sub["endpoint"])
        with mock.patch.object(pn, "send_one", return_value="ok") as send:
            self.assertEqual(ss.apply_push_ops([{"op": "push_test", "id": sid}], today), (1, []))
            send.assert_called_once()
        self.assertEqual(ss.apply_push_ops([{"op": "push_unsubscribe", "id": sid}], today), (1, []))
        self.assertEqual(pn.load_subscriptions(), [])

    def test_errors_are_reported(self):
        today = date(2026, 12, 8)
        applied, errors = ss.apply_push_ops([
            {"op": "push_subscribe", "subscription": {"endpoint": "https://evil.example.com/"}},
            {"op": "push_test", "id": "nope"},
        ], today)
        self.assertEqual(applied, 0)
        self.assertEqual(len(errors), 2)

    def test_gone_on_test_removes_device(self):
        today = date(2026, 12, 8)
        sub = make_sub()
        ss.apply_push_ops([{"op": "push_subscribe", "subscription": sub}], today)
        with mock.patch.object(pn, "send_one", return_value="gone"):
            _, errors = ss.apply_push_ops([{"op": "push_test", "id": pn.sub_id(sub["endpoint"])}], today)
        self.assertTrue(errors)
        self.assertEqual(pn.load_subscriptions(), [])

    def test_push_info(self):
        with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": ""}):
            info = ss.push_info()
        self.assertIsNone(info["public_key"])
        self.assertTrue(info["problem"])
        with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": make_pem()}):
            self.assertTrue(ss.push_info()["public_key"])

    def test_push_ops_split_from_category_ops(self):
        self.assertTrue(ss.is_push_op({"op": "push_test"}))
        self.assertFalse(ss.is_push_op({"op": "update"}))
        self.assertFalse(ss.is_push_op("push_test"))


_real_load, _real_save = pn.load_subscriptions, pn.save_subscriptions


def _load(path):
    return _real_load(path)


def _save(subs, path):
    return _real_save(subs, path)


if __name__ == "__main__":
    unittest.main()
