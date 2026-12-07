"""news_fetcher.py のユニットテスト(ネットワーク・APIキー不要)

実行: python -m unittest discover -s tests -v
"""

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import news_fetcher as nf  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 11, 24, 7, 0, tzinfo=nf.JST)
SINCE = NOW - timedelta(hours=nf.LOOKBACK_HOURS)


def art(url, title, hours_ago, source="src", lang="ja"):
    return {
        "title": title,
        "description": f"{title} の説明",
        "url": url,
        "source": source,
        "published": NOW - timedelta(hours=hours_ago),
        "lang": lang,
    }


class NormalizeUrlTest(unittest.TestCase):
    def test_variants_collapse(self):
        variants = [
            "http://www.example.com/news/1/",
            "https://example.com/news/1",
            "https://EXAMPLE.com/news/1?utm_source=rss&utm_medium=feed",
            "https://example.com/news/1#comments",
            "https://example.com/news/1?ref=rss",
        ]
        keys = {nf.normalize_url(u) for u in variants}
        self.assertEqual(keys, {"https://example.com/news/1"})

    def test_meaningful_query_kept(self):
        self.assertNotEqual(
            nf.normalize_url("https://example.com/a?id=1"),
            nf.normalize_url("https://example.com/a?id=2"),
        )


class SelectArticlesTest(unittest.TestCase):
    def test_old_duplicate_and_seen_are_dropped(self):
        today = NOW.date()
        seen = {nf.normalize_url("https://a.jp/seen"): "2026-11-23"}
        candidates = [
            art("https://a.jp/new", "新しい記事", 2),
            art("http://www.a.jp/new/", "新しい記事(URL違い)", 3),   # URL重複
            art("https://b.jp/other", "新しい記事", 4),               # 見出し重複
            art("https://a.jp/old", "古い記事", 80),                   # 72時間超
            art("https://a.jp/seen", "昨日配信済み", 5),               # 配信済み
            {**art("https://a.jp/nodate", "日付なし", 1), "published": None},
        ]
        stats = {}
        picked = nf.select_articles(candidates, SINCE, seen, today, set(), set(), stats)
        self.assertEqual([a["url"] for a in picked], ["https://a.jp/new"])
        self.assertEqual(stats, {"old": 2, "dup": 2, "seen": 1})

    def test_same_day_rerun_shows_again(self):
        today = NOW.date()
        seen = {nf.normalize_url("https://a.jp/today"): today.isoformat()}
        picked = nf.select_articles([art("https://a.jp/today", "今日の記事", 1)], SINCE, seen, today, set(), set())
        self.assertEqual(len(picked), 1)

    def test_cross_topic_dedupe(self):
        keys, titles = set(), set()
        first = nf.select_articles([art("https://a.jp/x", "共通", 1)], SINCE, {}, NOW.date(), keys, titles)
        second = nf.select_articles([art("https://a.jp/x/", "共通", 1)], SINCE, {}, NOW.date(), keys, titles)
        self.assertEqual((len(first), len(second)), (1, 0))

    def test_limit_and_order(self):
        cands = [art(f"https://a.jp/{i}", f"記事{i}", i) for i in range(1, 20)]
        picked = nf.select_articles(cands, SINCE, {}, NOW.date(), set(), set())
        self.assertEqual(len(picked), nf.MAX_ARTICLES_PER_TOPIC)
        self.assertEqual(picked[0]["url"], "https://a.jp/1")  # 新しい順


class OldTopicsDisappearTest(unittest.TestCase):
    """完了条件「古い話題が消えること」: 同じ記事が翌日以降に出てこない。"""

    def test_two_days(self):
        day1 = date(2026, 11, 24)
        day2 = date(2026, 11, 25)
        since2 = SINCE + timedelta(days=1)
        a = art("https://a.jp/1", "記事A", 5)
        b = art("https://a.jp/2", "記事B", 3)

        seen = {}
        picked1 = nf.select_articles([a, b], SINCE, seen, day1, set(), set())
        for p in picked1:
            seen.setdefault(p["key"], day1.isoformat())
        self.assertEqual(len(picked1), 2)

        # 翌日、A・B はまだ72時間以内だがフィードに残っている。新着は C のみ
        c = {**art("https://a.jp/3", "記事C", 1), "published": NOW + timedelta(hours=20)}
        picked2 = nf.select_articles([a, b, c], since2, seen, day2, set(), set())
        self.assertEqual([p["url"] for p in picked2], ["https://a.jp/3"])

        # さらに翌日、新着がなければカテゴリは空(=非表示)
        picked3 = nf.select_articles([a, b, c], since2 + timedelta(days=1), {**seen, picked2[0]["key"]: day2.isoformat()},
                                     date(2026, 11, 26), set(), set())
        self.assertEqual(picked3, [])


class SeenFileTest(unittest.TestCase):
    def test_retention_and_roundtrip(self):
        today = date(2026, 11, 24)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "data" / "seen_urls.json"
            nf.save_seen(path, {"https://a.jp/new": "2026-11-20", "https://a.jp/old": "2026-11-01"})
            loaded = nf.load_seen(path, today)
            self.assertEqual(loaded, {"https://a.jp/new": "2026-11-20"})

    def test_missing_or_broken(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "seen.json"
            self.assertEqual(nf.load_seen(path, date.today()), {})
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(nf.load_seen(path, date.today()), {})


RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Sample Feed</title><link>https://s.jp</link><description>d</description>
<item><title>RSS記事1</title><link>https://s.jp/1</link><description>&lt;p&gt;本文&amp;amp;説明&lt;/p&gt;</description>
<pubDate>Mon, 23 Nov 2026 08:00:00 +0900</pubDate></item>
<item><title>日付なし</title><link>https://s.jp/2</link></item>
</channel></rss>""".encode("utf-8")


ATOM_SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom Feed</title><id>tag:x</id><updated>2026-11-23T00:00:00Z</updated>
<entry><title>Atom記事</title><link rel="alternate" href="https://atom.jp/1"/><id>tag:x:1</id>
<published>2026-11-23T01:00:00Z</published><updated>2026-11-23T02:00:00Z</updated><summary>要約</summary></entry>
</feed>""".encode("utf-8")


class TitleDedupeTest(unittest.TestCase):
    def test_source_suffix_removed_only_when_matching(self):
        self.assertEqual(nf.normalize_title("Big News - Reuters", "Reuters"), nf.normalize_title("Big News"))
        self.assertNotEqual(nf.normalize_title("特集 - 前編", "ITmedia"), nf.normalize_title("特集 - 後編", "ITmedia"))


class NotionBlockTest(unittest.TestCase):
    def test_no_empty_rich_text(self):
        arts = [{**art(f"https://a.jp/{i}", f"記事{i}", i), "key": str(i)} for i in (1, 2)]
        data = nf.merge_summary(arts, {})
        data["items"][1]["summary"] = ""
        blocks = nf.build_notion_blocks([{"topic": nf.DEFAULT_TOPICS[0], "data": data}], NOW.date())

        def walk(bs):
            for b in bs:
                body = b[b["type"]]
                for rt in body.get("rich_text", []):
                    yield rt["text"]["content"]
                yield from walk(body.get("children", []))

        self.assertTrue(all(c for c in walk(blocks)))


class RssParseTest(unittest.TestCase):
    def test_parse_atom(self):
        entries = nf.parse_feed_entries(ATOM_SAMPLE, "https://atom.jp/feed")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["url"], "https://atom.jp/1")
        self.assertEqual(entries[0]["published"], datetime(2026, 11, 23, 1, 0, tzinfo=UTC))

    def test_parse(self):
        entries = nf.parse_feed_entries(RSS_SAMPLE, "https://s.jp/feed")
        self.assertEqual(len(entries), 1)
        e = entries[0]
        self.assertEqual(e["title"], "RSS記事1")
        self.assertEqual(e["source"], "Sample Feed")
        self.assertEqual(e["description"], "本文&説明")
        self.assertEqual(e["published"], datetime(2026, 11, 22, 23, 0, tzinfo=UTC))


TOYOKEIZAI_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>東洋経済オンライン</title>
<item><title>金儲けの手段と化す福祉事業､｢制度ハック｣に行政は苦戦 『障害者福祉ビジネス』市川亨氏に聞く | ライフ | 東洋経済オンライン</title>
<link>https://toyokeizai.net/articles/-/966602</link><pubDate>Sun, 06 Dec 2026 02:00:00 GMT</pubDate></item>
</channel></rss>""".encode("utf-8")

GOOGLE_NEWS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>"登山" - Google ニュース</title>
<item><title>北アルプスで初冠雪 - 信濃毎日新聞</title>
<link>https://news.google.com/rss/articles/abc</link>
<pubDate>Sun, 06 Dec 2026 02:00:00 GMT</pubDate>
<source url="https://www.shinmai.co.jp">信濃毎日新聞</source></item>
</channel></rss>""".encode("utf-8")


class CleanFeedTitleTest(unittest.TestCase):
    def test_toyokeizai_section_and_site_removed(self):
        t = nf.clean_feed_title(
            "少数精鋭の組織だからこそ､社員には｢考え抜くこと｣と伝えている | 政治・経済・投資 | 東洋経済オンライン",
            "東洋経済オンライン")
        self.assertEqual(t, "少数精鋭の組織だからこそ、社員には「考え抜くこと」と伝えている")

    def test_site_only_suffix_removed(self):
        self.assertEqual(nf.clean_feed_title("記事A | Publickey", "Publickey"), "記事A")

    def test_unrelated_pipe_kept(self):
        # 末尾が媒体名でなければ何も除かない
        self.assertEqual(nf.clean_feed_title("前編 | 後編", "東洋経済オンライン"), "前編 | 後編")

    def test_long_last_segment_not_treated_as_section(self):
        t = nf.clean_feed_title("見出し | これは分類名にしては長すぎる見出しの続き | 東洋経済オンライン",
                                "東洋経済オンライン")
        self.assertEqual(t, "見出し | これは分類名にしては長すぎる見出しの続き")

    def test_google_news_source_removed(self):
        self.assertEqual(nf.clean_feed_title("初冠雪 - 信濃毎日新聞", "Google ニュース", "信濃毎日新聞"),
                         "初冠雪")

    def test_title_equal_to_source_kept(self):
        self.assertEqual(nf.clean_feed_title("東洋経済オンライン", "東洋経済オンライン"), "東洋経済オンライン")

    def test_parse_toyokeizai(self):
        e = nf.parse_feed_entries(TOYOKEIZAI_SAMPLE, "https://toyokeizai.net/list/feed/rss")[0]
        self.assertEqual(
            e["title"], "金儲けの手段と化す福祉事業、「制度ハック」に行政は苦戦 『障害者福祉ビジネス』市川亨氏に聞く")
        self.assertEqual(e["source"], "東洋経済オンライン")

    def test_parse_google_news_uses_article_source(self):
        e = nf.parse_feed_entries(GOOGLE_NEWS_SAMPLE, "https://news.google.com/rss/search?q=x")[0]
        self.assertEqual(e["title"], "北アルプスで初冠雪")
        self.assertEqual(e["source"], "信濃毎日新聞")


class SummaryAndOutputTest(unittest.TestCase):
    def setUp(self):
        self.articles = [
            {**art("https://a.jp/1", "Title one", 1, lang="en"), "key": "k1"},
            {**art("https://a.jp/2", "記事2", 2), "key": "k2"},
        ]
        self.topic = nf.DEFAULT_TOPICS[0]

    def test_merge_summary(self):
        data = nf.merge_summary(self.articles, {
            "top_index": 2, "top_title": "トップ", "top_body": "本文", "trend": "傾向",
            "items": [{"index": 1, "title_ja": "記事1", "summary": "要約1"}],
        })
        self.assertEqual(data["top_index"], 2)
        self.assertEqual(data["items"][0]["title_ja"], "記事1")
        self.assertEqual(data["items"][1]["title_ja"], "記事2")  # 欠けた分は元の見出し

    def test_merge_summary_fallback(self):
        data = nf.merge_summary(self.articles, {"top_index": 99})
        self.assertEqual(data["top_index"], 1)
        self.assertEqual(data["top_title"], "Title one")

    def test_claude_failure_does_not_crash(self):
        client = mock.Mock()
        client.messages.create.side_effect = RuntimeError("boom")
        data = nf.summarize_with_claude(client, self.topic, self.articles)
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(client.messages.create.call_count, 2)

    def test_claude_json_with_noise(self):
        client = mock.Mock()
        payload = {"top_index": 1, "top_title": "T", "top_body": "B", "trend": "R",
                   "items": [{"index": 1, "title_ja": "一", "summary": "s1"},
                             {"index": 2, "title_ja": "二", "summary": "s2"}]}
        client.messages.create.return_value.content = [mock.Mock(text="```json\n" + json.dumps(payload) + "\n```")]
        data = nf.summarize_with_claude(client, self.topic, self.articles)
        self.assertEqual([i["title_ja"] for i in data["items"]], ["一", "二"])

    def test_outputs(self):
        data = nf.merge_summary(self.articles, {})
        sections = [{"topic": self.topic, "data": data}]
        blocks = nf.build_notion_blocks(sections, NOW.date())
        self.assertLessEqual(len(blocks), 100)
        self.assertEqual(blocks[0]["type"], "callout")
        news = nf.build_news_json(sections, NOW.date(), NOW)
        json.dumps(news, ensure_ascii=False)  # シリアライズできること
        self.assertEqual(news["date"], "2026-11-24")
        self.assertEqual(news["categories"][0]["id"], "tech")
        self.assertEqual(news["categories"][0]["color"], "blue")
        self.assertEqual(news["categories"][0]["items"][0]["published_at"], "2026-11-24T06:00+09:00")


class FindTodayPageTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict("os.environ", {"NOTION_TOKEN": "x"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def _resp(self, results):
        r = mock.Mock()
        r.raise_for_status.return_value = None
        r.json.return_value = {"results": results}
        return r

    def test_found(self):
        with mock.patch.object(nf.requests, "post", return_value=self._resp([{"url": "https://notion.so/p"}])) as post:
            self.assertEqual(nf.find_today_page(date(2026, 11, 24)), "https://notion.so/p")
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["filter"], {"property": "Date", "date": {"equals": "2026-11-24"}})

    def test_not_found(self):
        with mock.patch.object(nf.requests, "post", return_value=self._resp([])):
            self.assertIsNone(nf.find_today_page(date(2026, 11, 24)))

    def test_error_means_continue(self):
        with mock.patch.object(nf.requests, "post", side_effect=nf.requests.ConnectionError("x")):
            self.assertIsNone(nf.find_today_page(date(2026, 11, 24)))


def cat_page(label, key="", enabled=True, order=None, color="blue", query="q", lang="en",
             feeds="", emoji="🤖", page_id="425ac7c3-d2da-8123-a87e-ffd8385a342f"):
    """設定DBの1行(Notion API の page オブジェクト)を作る。"""
    rt = lambda v: {"type": "rich_text", "rich_text": [{"plain_text": v}] if v else []}
    return {
        "id": page_id,
        "icon": {"type": "emoji", "emoji": emoji} if emoji else None,
        "properties": {
            "Label": {"type": "title", "title": [{"plain_text": label}] if label else []},
            "Enabled": {"type": "checkbox", "checkbox": enabled},
            "Order": {"type": "number", "number": order},
            "Key": rt(key),
            "Color": {"type": "select", "select": {"name": color} if color else None},
            "Query": rt(query),
            "Language": {"type": "select", "select": {"name": lang} if lang else None},
            "Feeds": rt(feeds),
        },
    }


class CategoryParseTest(unittest.TestCase):
    def test_full_row(self):
        topic, warn = nf.parse_category_page(cat_page(
            "テクノロジー・AI", key="Tech", order=1, feeds="https://a.jp/rss\nhttps://b.jp/atom.xml"))
        self.assertIsNone(warn)
        self.assertEqual(topic["id"], "tech")
        self.assertEqual(topic["color"], "blue_background")
        self.assertEqual(topic["emoji"], "🤖")
        self.assertEqual(topic["feeds"], ["https://a.jp/rss", "https://b.jp/atom.xml"])

    def test_defaults_and_bad_feed(self):
        topic, warn = nf.parse_category_page(cat_page(
            "登山", key="", color=None, query="", lang=None, emoji=None, feeds="https://y.jp/feed, yamahack"))
        self.assertEqual(topic["id"], "c425ac7c3")  # Key 未入力はページIDから
        self.assertEqual(topic["color"], "gray_background")
        self.assertEqual(topic["emoji"], "📰")
        self.assertEqual(topic["feeds"], ["https://y.jp/feed"])
        self.assertIn("yamahack", warn)

    def test_unusable_rows(self):
        self.assertIsNone(nf.parse_category_page(cat_page(""))[0])
        self.assertIsNone(nf.parse_category_page(cat_page("空", query="", feeds=""))[0])

    def test_enabled_order_dedupe_and_cap(self):
        pages = [cat_page("off", key="off", enabled=False, order=0)]
        pages += [cat_page(f"cat{i}", key=f"k{i}", order=10 - i) for i in range(10)]
        pages.append(cat_page("dup", key="k9", order=100))
        topics, warnings = nf.topics_from_pages(pages)
        self.assertEqual(len(topics), nf.MAX_CATEGORIES)
        self.assertEqual(topics[0]["label"], "cat9")  # Order の小さい順
        self.assertNotIn("off", [t["label"] for t in topics])
        self.assertEqual(len({t["id"] for t in topics}), len(topics))
        self.assertTrue(any("超えた" in w for w in warnings))

    def test_per_topic_limit_keeps_budget(self):
        self.assertEqual(nf.per_topic_limit(4), 8)
        self.assertEqual(nf.per_topic_limit(5), 6)
        self.assertEqual(nf.per_topic_limit(8), 4)
        for n in range(1, nf.MAX_CATEGORIES + 1):
            self.assertLessEqual(n * nf.per_topic_limit(n), nf.ARTICLE_BUDGET)


class LoadTopicsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "categories.json"
        self.env = mock.patch.dict("os.environ", {"NOTION_TOKEN": "x"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _resp(self, pages):
        r = mock.Mock()
        r.raise_for_status.return_value = None
        r.json.return_value = {"results": pages, "has_more": False}
        return r

    def test_notion_success_writes_cache(self):
        with mock.patch.object(nf.requests, "post", return_value=self._resp([cat_page("A", key="a")])):
            topics, src = nf.load_topics(self.cache, save_cache=True, now=NOW)
        self.assertEqual((src, [t["id"] for t in topics]), ("notion", ["a"]))
        self.assertEqual(nf.load_cached_topics(self.cache)[0]["id"], "a")

    def test_dry_run_does_not_write_cache(self):
        with mock.patch.object(nf.requests, "post", return_value=self._resp([cat_page("A", key="a")])):
            nf.load_topics(self.cache, save_cache=False, now=NOW)
        self.assertFalse(self.cache.exists())

    def test_failure_uses_cache_then_default(self):
        with mock.patch.object(nf.requests, "post", side_effect=nf.requests.ConnectionError("x")):
            topics, src = nf.load_topics(self.cache)
            self.assertEqual(src, "default")
            self.assertEqual([t["id"] for t in topics], [t["id"] for t in nf.DEFAULT_TOPICS])
            nf.save_cached_topics(self.cache, [{"id": "z", "label": "Z", "emoji": "🧪"}], NOW)
            topics, src = nf.load_topics(self.cache)
            self.assertEqual((src, topics[0]["id"]), ("cache", "z"))

    def test_all_disabled_means_no_categories(self):
        with mock.patch.object(nf.requests, "post", return_value=self._resp([cat_page("A", enabled=False)])):
            self.assertEqual(nf.load_topics(self.cache), ([], "notion"))

    def test_enabled_but_broken_falls_back(self):
        with mock.patch.object(nf.requests, "post", return_value=self._resp([cat_page("A", query="", feeds="")])):
            self.assertEqual(nf.load_topics(self.cache)[1], "default")

    def test_pagination(self):
        first, second = mock.Mock(), mock.Mock()
        for r in (first, second):
            r.raise_for_status.return_value = None
        first.json.return_value = {"results": [cat_page("A", key="a")], "has_more": True, "next_cursor": "c1"}
        second.json.return_value = {"results": [cat_page("B", key="b")], "has_more": False}
        with mock.patch.object(nf.requests, "post", side_effect=[first, second]) as post:
            pages = nf.fetch_category_pages()
        self.assertEqual(len(pages), 2)
        self.assertEqual(post.call_args.kwargs["json"]["start_cursor"], "c1")

    def test_no_query_skips_newsapi(self):
        with mock.patch.object(nf.requests, "get") as get:
            self.assertEqual(nf.fetch_newsapi({"query": "", "feeds": []}, SINCE), [])
        get.assert_not_called()

    def test_selection_respects_limit(self):
        cands = [art(f"https://a.jp/{i}", f"記事{i}", i) for i in range(1, 20)]
        picked = nf.select_articles(cands, SINCE, {}, NOW.date(), set(), set(), limit=4)
        self.assertEqual(len(picked), 4)


class JstTest(unittest.TestCase):
    def test_today_is_jst_at_utc_22(self):
        fake_utc = datetime(2026, 11, 23, 22, 0, tzinfo=UTC)  # = JST 11/24 07:00
        self.assertEqual(fake_utc.astimezone(nf.JST).date(), date(2026, 11, 24))


if __name__ == "__main__":
    unittest.main()
