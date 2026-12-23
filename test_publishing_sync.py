"""Offline regression tests for the publishing workflow."""
import unittest
from unittest.mock import patch

import generate_substack_status as status
import sync_youtube as yt


class PublishingTests(unittest.TestCase):
    def test_channel_and_opening_link(self):
        xml = f"""<feed xmlns:yt="urn:yt"><yt:channelId>{yt.CHANNEL[2:]}</yt:channelId>
        <entry><yt:channelId>{yt.CHANNEL}</yt:channelId><yt:videoId>VuOOH_qjpOc</yt:videoId>
        <title>Episode 2</title><description>https://blog.naver.com/4-fire/224526609232
        Related: https://blog.naver.com/4-fire/224526276927</description></entry></feed>"""
        state = {"by_log_no": {}, "unmatched": {}}
        rows = [{"naver": {"logNo": n}} for n in ("224526609232", "224526276927")]
        yt.merge(state, yt.parse(xml.encode()), rows)
        self.assertIn("VuOOH_qjpOc", state["by_log_no"]["224526609232"])
        for wrong in (xml.replace(yt.CHANNEL, "wrong"), xml.replace(yt.CHANNEL[2:], "wrong", 1)):
            with self.assertRaises(ValueError):
                yt.parse(wrong.encode())

    def test_recent_only(self):
        base = status.DEFAULT_SUBSTACK_BASE
        feed = {"status": "ok", "feed": {"url": base + "/feed"}, "items": [
            {"link": base + "/p/new", "title": "New", "pubDate": "2026-12-23 01:00:00",
             "content": "https://blog.naver.com/4-fire/123456789"},
            {"link": "https://example.com/p/fake", "title": "Fake", "pubDate": "2026-12-23"}]}
        with patch.object(status, "get_json", return_value=feed):
            posts = status.recent_rss_posts(base)
        self.assertEqual(list(posts), [base + "/p/new"])
        manifest = {"version": 2, "mappings": {"123456788": {"status": "published",
                    "substack": [{"url": base + "/p/old"}]}}}
        index = {"posts": [{"logNo": str(i), "title": "post", "date": "2026-12-23"}
                           for i in (123456788, 123456789)]}
        changes = status.auto_match_unmapped_substack(index, manifest, posts)
        self.assertEqual(changes[0]["logNo"], "123456789")
        rows, _ = status.build_status(index, manifest, posts, True, partial=True)
        self.assertEqual([r["status"] for r in rows], ["published", "published"])

    def test_cards(self):
        state = {"by_log_no": {"1": {"VuOOH_qjpOc": "YouTube", "kewlCm8eGKc": "YouTube"}},
                 "unmatched": {}, "videos": {}}
        with patch.object(yt, "read_card", side_effect=[{"card": "summary_large_image"}, {"card": "player"}]):
            yt.refresh_cards(state)
        with patch.object(status, "YOUTUBE", state):
            self.assertEqual(status.card_cell({"naver": {"logNo": "1"}}), "🟢 Large<br>🟠 Player")
            self.assertEqual(status.card_cell({"naver": {"logNo": "2"}}), "—")

    def test_history(self):
        key = "kewlCm8eGKc"
        state = {"cards": {}, "videos": {}, "unmatched": {}, "by_log_no": {}}
        yt.record(state, key, "t1", {"card": "player", "views": 93, "embed": True})
        yt.record(state, key, "t2", {"views": 95})
        yt.record(state, key, "t3", {})
        yt.record(state, key, "t4", {"card": "summary_large_image", "embed": False})
        yt.record(state, key, "t5", {"card": "summary_large_image"})
        self.assertEqual(len(state["cards"][key]["history"]), 4)
        with patch.object(status, "YOUTUBE", state):
            self.assertEqual(status.video_metrics(key), ("95", "+2"))
            report = "\n".join(status.video_history())
            self.assertEqual(report.count("Player → Large"), 1)
            self.assertIn("t4 | t1", report)

    def test_watch(self):
        key = "kewlCm8eGKc"
        html = ('<meta property="og:url" content="https://www.youtube.com/watch?v=' + key +
                '"><meta name="twitter:card" content="player"></head>'
                'var ytInitialPlayerResponse = {"videoDetails":{"videoId":"' + key +
                '","channelId":"' + yt.CHANNEL + '","viewCount":"0"},'
                '"playabilityStatus":{"playableInEmbed":false}};')
        self.assertEqual(yt.parse_watch(key, html), {"views": 0, "embed": False, "card": "player"})
        self.assertEqual(yt.parse_watch("other", html), {})

    def test_separate_sources(self):
        key = "kewlCm8eGKc"
        state = {"cards": {}, "videos": {}, "unmatched": {key: "ABCL"}, "by_log_no": {}}
        yt.record(state, key, "t1", {"views": 93, "source": "feed"})
        yt.record(state, key, "t2", {"views": 89, "source": "watch"})
        with patch.object(yt, "read_card", return_value={"views": 90, "card": "player"}):
            yt.refresh_cards(state, {key: {"views": 94}})
        with patch.object(status, "YOUTUBE", state):
            self.assertEqual(status.video_metrics(key), ("94", "+1"))
        self.assertEqual(state["cards"][key]["history"][-1]["watch_views"], 90)
