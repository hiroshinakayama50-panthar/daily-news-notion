"""podcast.py のユニットテスト(ネットワーク・APIキー不要)

実行: python -m unittest discover -s tests -v
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import podcast as pc  # noqa: E402

NEWS = {
    "date": "2026-12-10",
    "categories": [
        {"label": "テクノロジー・AI", "top": {"title": "AIがABC予想を証明か", "body": "数学者らが発表した。", "url": "u1"},
         "items": [{"title": "AIがABC予想を証明か", "summary": "s", "url": "u1"},
                   {"title": "半導体に巨額投資", "summary": "15兆円規模。", "url": "u2"}]},
        {"label": "F1", "top": {}, "items": [{"title": "岩佐が4番手", "summary": "アブダビテスト。", "url": "u3"},
                                              {"title": "ハジャー最速", "summary": "総合トップ。", "url": "u4"}]},
        {"label": "空のカテゴリ", "items": []},
    ],
}


def fake_client(text, input_tokens=900, output_tokens=1400, stop="end_turn", thinking=False):
    blocks = [SimpleNamespace(type="text", text=text)]
    if thinking:
        blocks.insert(0, SimpleNamespace(type="thinking", thinking="考え中", text=None))
    msg = SimpleNamespace(content=blocks, stop_reason=stop,
                          usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens))
    client = mock.Mock()
    client.messages.create.return_value = msg
    return client


class StoriesAndPromptTest(unittest.TestCase):
    def test_pick_stories(self):
        cats = pc.pick_stories(NEWS)
        self.assertEqual([c["label"] for c in cats], ["テクノロジー・AI", "F1"])
        self.assertEqual([s["title"] for s in cats[0]["stories"]], ["AIがABC予想を証明か", "半導体に巨額投資"])
        # トップがないカテゴリは先頭2件
        self.assertEqual([s["title"] for s in cats[1]["stories"]], ["岩佐が4番手", "ハジャー最速"])

    def test_prompt_has_date_and_material(self):
        p = pc.build_prompt(NEWS)
        self.assertIn("12月10日、木曜日のデイブレイク", p)
        self.assertIn("■ F1", p)
        self.assertIn("その他: 半導体に巨額投資", p)
        self.assertNotIn("空のカテゴリ", p)


class ScriptTest(unittest.TestCase):
    def test_clean_script(self):
        raw = "# 見出し\n**おはようございます**。🌅\n- 箇条書き https://x.jp/a\n\n\n\n次の段落。"
        self.assertEqual(pc.clean_script(raw), "見出し\nおはようございます。\n箇条書き\n\n次の段落。")

    def test_trim_to_sentence(self):
        self.assertEqual(pc.trim_to("あいう。えおか。きく", 6), "あいう。")
        self.assertEqual(pc.trim_to("短い。", 10), "短い。")

    def test_write_script_with_claude(self):
        body = "おはようございます。" + "ニュースです。" * 150
        client = fake_client(body)
        text, source = pc.write_script(NEWS, client)
        self.assertEqual(source, "claude")
        self.assertLessEqual(len(text), pc.MAX_CHARS)
        self.assertEqual(client.messages.create.call_args.kwargs["model"], "claude-haiku-5-5")

    def test_truncated_script_is_rejected_and_thinking_ignored(self):
        body = "おはようございます。" + "ニュースです。" * 150
        self.assertEqual(pc.write_script(NEWS, fake_client(body, stop="max_tokens"))[1], "template")
        text, source = pc.write_script(NEWS, fake_client(body, thinking=True))
        self.assertEqual(source, "claude")
        self.assertNotIn("考え中", text)

    def test_short_or_failed_script_falls_back(self):
        text, source = pc.write_script(NEWS, fake_client("短すぎ。"))
        self.assertEqual(source, "template")
        self.assertTrue(text.startswith("おはようございます。12月10日、木曜日のデイブレイクです。"))
        self.assertTrue(text.endswith("いってらっしゃい。"))
        client = mock.Mock()
        client.messages.create.side_effect = RuntimeError("down")
        self.assertEqual(pc.write_script(NEWS, client)[1], "template")

    def test_no_key_uses_template(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertEqual(pc.write_script(NEWS)[1], "template")


class ChunkTest(unittest.TestCase):
    def test_split_chunks_respects_limit_and_keeps_text(self):
        text = "\n\n".join(["あ" * 50 + "。"] * 30 + ["い" * 700])
        chunks = pc.split_chunks(text, 200)
        self.assertTrue(all(len(c) <= 200 for c in chunks))
        self.assertEqual("".join(chunks).replace("\n", ""), text.replace("\n", ""))

    def test_short_text_is_one_chunk(self):
        self.assertEqual(pc.split_chunks("一つ。\n\n二つ。"), ["一つ。\n二つ。"])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg がない環境")
class JoinTest(unittest.TestCase):
    def test_join_real_mp3(self):
        with tempfile.TemporaryDirectory() as d:
            parts = []
            for sec in (1, 2):
                p = Path(d) / f"s{sec}.mp3"
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                                f"anullsrc=r=24000:cl=mono", "-t", str(sec), str(p)], check=True)
                parts.append(p.read_bytes())
            out = Path(d) / "out.mp3"
            duration = pc.join_mp3(parts, out)
            self.assertAlmostEqual(duration, 3.0, delta=0.3)
            self.assertGreater(out.stat().st_size, 1000)


class EpisodesAndFeedTest(unittest.TestCase):
    def ep(self, date):
        return pc.make_episode({**NEWS, "date": date}, "台本。", 1_900_000, 241.6, "claude",
                               datetime(2026, 12, 10, 7, 3, tzinfo=pc.JST))

    def test_make_episode(self):
        e = self.ep("2026-12-10")
        self.assertEqual(e["title"], "12月10日(木)のデイブレイク")
        self.assertEqual(e["url"], f"{pc.APP_URL}podcast/audio/daybreak-2026-12-10.mp3")
        self.assertEqual(e["description"], "AIがABC予想を証明か / 岩佐が4番手")

    def test_merge_keeps_newest_and_replaces_same_day(self):
        eps = []
        for day in range(1, 20):
            eps = pc.merge_episodes(eps, self.ep(f"2026-12-{day:02d}"))
        self.assertEqual(len(eps), pc.KEEP_EPISODES)
        self.assertEqual(eps[0]["date"], "2026-12-19")
        eps = pc.merge_episodes(eps, {**self.ep("2026-12-19"), "bytes": 1})
        self.assertEqual(len(eps), pc.KEEP_EPISODES)
        self.assertEqual(eps[0]["bytes"], 1)

    def test_old_release_urls_are_rewritten(self):
        old = {**self.ep("2026-12-09"), "url": "https://github.com/x/y/releases/download/podcast/daybreak-2026-12-09.mp3"}
        eps = pc.merge_episodes([old], self.ep("2026-12-10"))
        self.assertTrue(all(e["url"].startswith(pc.APP_URL + "podcast/audio/") for e in eps))

    def test_feed_is_valid_rss(self):
        eps = [self.ep("2026-12-10"), {**self.ep("2026-12-09"), "title": "A & B <テスト>"}]
        xml = pc.build_feed(eps, datetime(2026, 12, 10, 7, 5, tzinfo=pc.JST))
        root = ET.fromstring(xml)
        ns = {"itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd"}
        items = root.findall("./channel/item")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1].find("title").text, "A & B <テスト>")
        enc = items[0].find("enclosure")
        self.assertEqual(enc.get("type"), "audio/mpeg")
        self.assertEqual(enc.get("length"), "1900000")
        self.assertEqual(items[0].find("itunes:duration", ns).text, "00:04:02")
        self.assertEqual(root.find("./channel/itunes:block", ns).text, "Yes")
        self.assertIn("+0900", items[0].find("pubDate").text)

    def test_episodes_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "p" / "episodes.json"
            self.assertEqual(pc.load_episodes(path), [])
            pc.save_episodes([self.ep("2026-12-10")], path)
            self.assertEqual(pc.load_episodes(path)[0]["date"], "2026-12-10")
            self.assertEqual(json.loads(path.read_text())["feed"], pc.FEED_URL)


class ReleaseTest(unittest.TestCase):
    def test_upload_creates_release_and_prunes(self):
        calls = []

        def gh(*args, check=True):
            calls.append(args)
            if args[:2] == ("release", "view") and "--json" not in args:
                return SimpleNamespace(returncode=1, stdout="")
            if "--json" in args:
                assets = [{"name": "daybreak-2026-12-10.mp3"}, {"name": "daybreak-2026-11-01.mp3"}, {"name": "other.txt"}]
                return SimpleNamespace(returncode=0, stdout=json.dumps({"assets": assets}))
            return SimpleNamespace(returncode=0, stdout="")

        with mock.patch.object(pc, "_gh", side_effect=gh):
            pc.upload_release(Path("/tmp/daybreak-2026-12-10.mp3"), {"daybreak-2026-12-10.mp3"})
        kinds = [c[1] for c in calls]
        self.assertIn("create", kinds)
        self.assertIn("upload", kinds)
        deleted = [c[3] for c in calls if c[1] == "delete-asset"]
        self.assertEqual(deleted, ["daybreak-2026-11-01.mp3"])  # 一覧にない古い音声だけ消す


class MainTest(unittest.TestCase):
    def test_skips_without_openai_key_or_when_done(self):
        with tempfile.TemporaryDirectory() as d:
            news = Path(d) / "news.json"
            news.write_text(json.dumps(NEWS, ensure_ascii=False), encoding="utf-8")
            eps = Path(d) / "episodes.json"
            with mock.patch.object(pc, "NEWS_PATH", news), mock.patch.object(pc, "EPISODES_PATH", eps), \
                    mock.patch.object(pc, "load_episodes", lambda path=None: pc.json.loads(eps.read_text())["episodes"] if eps.exists() else []), \
                    mock.patch.object(pc, "synthesize") as synth, mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
                self.assertEqual(pc.main([]), 0)
                synth.assert_not_called()
                eps.write_text(json.dumps({"episodes": [{"date": "2026-12-10"}]}), encoding="utf-8")
                with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
                    self.assertEqual(pc.main([]), 0)  # 作成済み
                synth.assert_not_called()

    def test_full_flow_with_fakes(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            news = d / "news.json"
            news.write_text(json.dumps(NEWS, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(pc, "NEWS_PATH", news), \
                    mock.patch.object(pc, "EPISODES_PATH", d / "episodes.json"), \
                    mock.patch.object(pc, "FEED_PATH", d / "feed.xml"), \
                    mock.patch.object(pc, "load_episodes", lambda path=None: []), \
                    mock.patch.object(pc, "save_episodes", lambda eps, path=None: (d / "episodes.json").write_text(json.dumps({"episodes": eps}))), \
                    mock.patch.object(pc, "write_script", return_value=("おはようございます。\n\n以上です。", "claude")), \
                    mock.patch.object(pc, "synthesize", return_value=b"ID3fake"), \
                    mock.patch.object(pc, "join_mp3", side_effect=lambda parts, out: (out.write_bytes(b"x" * 2000), 240.0)[1]), \
                    mock.patch.object(pc, "upload_release") as up, \
                    mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
                self.assertEqual(pc.main([]), 0)
            up.assert_called_once()
            saved = json.loads((d / "episodes.json").read_text())["episodes"]
            self.assertEqual(saved[0]["duration"], 240.0)
            self.assertIn("daybreak-2026-12-10", (d / "feed.xml").read_text())


if __name__ == "__main__":
    unittest.main()
