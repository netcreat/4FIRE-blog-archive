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


    def test_shared_citations_only_require_review(self):
        base = status.DEFAULT_SUBSTACK_BASE
        url = base + "/p/old-pentagon"
        item = {"url": url, "title": "Pentagon", "_rss_fingerprint": {
            "urls": {"https://www.darpa.mil/a", "https://www.darpa.mil/b", "https://www.darpa.mil/c"},
            "ids": {"DARPA", "IBM", "QPU", "NVIDIA", "GPU"}, "original_naver_ids": []}}
        manifest = {"version": 2, "mappings": {}}
        index = {"posts": [{"logNo": "224533694560", "title": "IonQ annual review"}]}
        with patch.object(status, "read_naver_fingerprint", return_value={"urls": item["_rss_fingerprint"]["urls"], "ids": item["_rss_fingerprint"]["ids"]}):
            self.assertEqual(status.auto_match_unmapped_substack(index, manifest, {url: item}), [])
        self.assertEqual(manifest["mappings"], {})
        self.assertEqual(item["match_review"]["candidates"][0]["score"], 350)
        rows, unmatched = status.build_status(index, manifest, {url: item}, True)
        self.assertEqual(rows[0]["status"], "missing")
        self.assertEqual(unmatched[0]["match_review"]["reason"], "no_explicit_original")

    def test_original_already_mapped_never_falls_through(self):
        base = status.DEFAULT_SUBSTACK_BASE
        url = base + "/p/the-pentagons-350-million-quantum"
        manifest = {"version": 2, "mappings": {"224435960562": {"status": "published", "substack": [{"url": "https://substack.com/home/post/p-219518246", "post_id": "219518246"}]}}}
        index = {"posts": [{"logNo": n, "title": "post"} for n in ("224435960562", "224533694560")]}
        body = '<p>Original Korean version: <a href="https://blog.naver.com/4-fire/224435960562">Read Korean</a></p><p>Related: https://blog.naver.com/4-fire/224533694560</p>'
        fp = status.article_fingerprint(body, "2026-10-09")
        item = {"url": url, "title": "Pentagon", "_rss_fingerprint": fp}
        with patch.object(status, "read_naver_fingerprint", side_effect=AssertionError("must not fuzzy match")):
            self.assertEqual(status.auto_match_unmapped_substack(index, manifest, {url: item}), [])
        self.assertEqual(item["match_review"]["reason"], "original_already_mapped_or_unknown")
        self.assertNotIn("224533694560", manifest["mappings"])

    def test_alias_identity_preserves_existing_mapping(self):
        base = status.DEFAULT_SUBSTACK_BASE
        url = base + "/p/cisco-quantum-summit-2026-day-2-panel"
        manifest = {"version": 2, "mappings": {"224444553990": {"status": "published", "relationship": "one_to_one", "substack": [{"url": "https://substack.com/home/post/p-220947419", "post_id": "220947419"}]}}}
        index = {"posts": [{"logNo": n, "title": "post"} for n in ("224444553990", "224445836524")]}
        public = {url: {"url": url, "post_id": 220947419, "title": "Cisco Day 2"}}
        with patch.object(status, "fetch_substack_fingerprint", side_effect=AssertionError("already mapped identity")):
            self.assertEqual(status.auto_match_unmapped_substack(index, manifest, public), [])
        rows, unmatched = status.build_status(index, manifest, public, True)
        self.assertFalse(unmatched)
        self.assertEqual({r["naver"]["logNo"]: r["status"] for r in rows}, {"224444553990": "published", "224445836524": "missing"})

    def test_identity_dedup_discovered_by_article(self):
        url = status.DEFAULT_SUBSTACK_BASE + "/p/alias"
        manifest = {"version": 2, "mappings": {"224444553990": {"status": "published", "substack": [{"url": "https://substack.com/home/post/p-220947419"}]}}}
        index = {"posts": [{"logNo": n} for n in ("224444553990", "224445836524")]}
        public = {url: {"url": url, "title": "alias"}}
        with patch.object(status, "fetch_substack_fingerprint", return_value={"post_id": "220947419", "original_naver_ids": ["224445836524"]}):
            self.assertEqual(status.auto_match_unmapped_substack(index, manifest, public), [])
        self.assertEqual(public[url]["post_id"], "220947419")
        self.assertNotIn("224445836524", manifest["mappings"])

    def test_only_explicit_author_backlinks(self):
        source = 'https://blog.naver.com/4-fire/224511359633'
        other = 'https://blog.naver.com/4-fire/224511646280'
        self.assertEqual(status.extract_original_naver_ids(f'<p>Related article: <a href="{source}">read</a></p>'), [])
        self.assertEqual(status.extract_original_naver_ids(f'<script>"Original Korean version: {source}"</script><p>Related: {other}</p>'), [])
        self.assertEqual(status.extract_original_naver_ids(f'<p>Original Korean version: <a href="{source}">read</a></p>'), ['224511359633'])
        self.assertEqual(status.extract_original_naver_ids(f'<p>네이버 원문: {source}</p>'), ['224511359633'])
        self.assertEqual(status.extract_original_naver_ids(f'{source}\n{other}'), ['224511359633','224511646280'])
        self.assertEqual(status.extract_original_naver_ids(f'<h2>Original Korean versions</h2><ul><li><a href="{source}">Honeywell</a></li><li><a href="{other}">Optical clocks</a></li></ul>'), ['224511359633','224511646280'])
        self.assertEqual(status.extract_original_naver_ids('<p>Original Korean version: https://blog.naver.com/other/224511359633</p>'), [])

    def test_combined_originals_and_existing_manual_entries(self):
        base = status.DEFAULT_SUBSTACK_BASE
        ids = ['224511359633', '224511646280']
        url = base + '/p/combined'
        body = ''.join('<p>Original Korean version: https://blog.naver.com/4-fire/' + n + '</p>' for n in ids)
        item = {"url": url, "_rss_fingerprint": status.article_fingerprint(body,"2026-12-11")}
        index = {"posts": [{"logNo": n} for n in ids]}
        manifest = {"version": 2, "mappings": {}}
        self.assertEqual(status.auto_match_unmapped_substack(index,manifest,{url:item}), [])
        self.assertEqual(item['match_review']['reason'], 'multiple_originals')
        manifest['mappings'] = {n: {"status":"published", "relationship":"combined", "substack":[{"url":url}]} for n in ids}
        rows, unmatched = status.build_status(index, manifest, {url:item}, True)
        self.assertEqual([r['status'] for r in rows], ['published','published'])
        self.assertFalse(unmatched)

    def test_explicit_new_post_is_matched_once(self):
        base = status.DEFAULT_SUBSTACK_BASE
        ids = ["224533694560", "224445836524"]
        index = {"posts": [{"logNo": n} for n in ids]}
        manifest = {"version": 2, "mappings": {}}
        public = {}
        for slug, n in zip(('new', 'alias'), ids):
            url = base + '/p/' + slug
            public[url] = {"url":url,"title":slug,"post_id":"123456789","_rss_fingerprint":status.article_fingerprint(f'<p>Original Korean version: https://blog.naver.com/4-fire/{n}</p>', '2026-12-28')}
        self.assertEqual(len(status.auto_match_unmapped_substack(index, manifest, public)), 1)
        self.assertEqual(list(manifest['mappings']), [ids[0]])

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
