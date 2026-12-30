"""Edge-case and regression tests for the scraper package."""

import time
import unittest
from typing import Any
from unittest import mock

from playwright import async_api

import data
import scraper
import utils


class ScraperEdgeTest(unittest.IsolatedAsyncioTestCase):
    """Regression and branch-coverage tests for Threads/Instagram scrapers."""

    def test_threads_duplicate_media_merges_missing_text(self) -> None:
        """Verifies media blocks preserve existing text or fill missing text."""
        overlap_html = """
        <script type="application/json">
        {
            "thread_items": [
                {"post": {"id": "1_1", "code": "C1", "taken_at": 100,
                          "user": {"username": "u"},
                          "caption": {"text": "ok"}}},
                {"post": {"id": "2_1", "code": "C2", "taken_at": 90,
                          "user": {"username": "u"},
                          "caption": {"text": ""}}}
            ],
            "blocks": [
                {"media": {"id": "1_1", "code": "C1", "taken_at": 100,
                           "user": {"username": "u"},
                           "caption": {"text": "overwrite"}}},
                {"media": {"id": "2_1", "code": "C2", "taken_at": 90,
                           "user": {"username": "u"},
                           "caption": {"text": "filled"}}}
            ]
        }
        </script>
        """
        overlap_posts = scraper.extract_threads_posts_from_html(overlap_html)
        by_id = {p["id"]: p for p in overlap_posts}
        self.assertEqual(by_id["1_1"]["text"], "ok")
        self.assertEqual(by_id["2_1"]["text"], "filled")

    async def test_wait_for_posts_succeeds_after_scroll(self) -> None:
        """Verifies wait_for_posts skips final timeout if second wait works."""
        scroll_page = mock.MagicMock()
        scroll_page.wait_for_selector = mock.AsyncMock(
            side_effect=[async_api.Error("First timeout"), mock.MagicMock()]
        )
        scroll_page.evaluate = mock.AsyncMock()
        scroll_page.wait_for_timeout = mock.AsyncMock()
        await scraper.wait_for_posts(scroll_page)
        scroll_page.wait_for_timeout.assert_not_called()

    async def test_instagram_edge_branches_and_platform_casing(self) -> None:
        """Verifies IG null media, first-pass posts, and platform casing."""
        null_ig_html = (
            '<script type="application/json">'
            '{"code":"ABC","pk":"123","image_versions2":null}'
            "</script>"
        )
        post = scraper.extract_instagram_single_post_from_html(
            null_ig_html, "ABC"
        )
        self.assertIsNotNone(post)
        self.assertEqual(post["media_urls"], [])

        no_uri_html = (
            '<script type="application/json">'
            '{"xig_user_by_username":{"username":"nasa","full_name":"NASA",'
            '"polaris_ordered_timeline_connection":{"edges":[{"node":'
            '{"pk":"123","code":"C1"}}]}}}</script>'
        )
        ig_posts = scraper.extract_instagram_posts_from_html(no_uri_html)
        self.assertEqual(len(ig_posts), 1)
        self.assertEqual(ig_posts[0]["media_urls"], [])

        mock_page = mock.MagicMock(
            url="https://www.instagram.com/nasa/",
            goto=mock.AsyncMock(),
            keyboard=mock.MagicMock(press=mock.AsyncMock()),
            wait_for_timeout=mock.AsyncMock(),
            evaluate=mock.AsyncMock(),
            content=mock.AsyncMock(return_value=no_uri_html),
            close=mock.AsyncMock(),
        )
        mock_context = mock.MagicMock(
            new_page=mock.AsyncMock(return_value=mock_page),
        )
        mock_context.__aenter__ = mock.AsyncMock(return_value=mock_context)
        mock_context.__aexit__ = mock.AsyncMock(return_value=None)
        mock_browser = mock.MagicMock(
            new_context=mock.AsyncMock(return_value=mock_context)
        )

        res = await scraper.scrape_user_posts(
            mock_browser, "nasa", platform="Instagram"
        )
        self.assertEqual(len(res), 1)
        mock_page.evaluate.assert_not_called()

        with mock.patch(
            "scraper.scrape_instagram_post_by_id",
            new_callable=mock.AsyncMock,
            return_value=post,
        ) as mock_ig_post:
            got = await scraper.scrape_post_by_id(
                mock_browser, "ABC", platform="Instagram"
            )
            self.assertEqual(got, post)
            mock_ig_post.assert_called_once()

    def test_extract_json_scripts_linear_no_redos(self) -> None:
        """Verifies extract_json_scripts runs linearly on adversarial HTML."""
        adversarial = (
            '<script type="text/javascript">ignored()</script>'
            + '<script type="application/json" ' * 500
            + "<script type='application/json'>{\"ok\": 1}</script>"
            + '<script type="application/json">unclosed'
        )
        start = time.monotonic()
        blocks = scraper.extract_json_scripts(adversarial)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.2)
        self.assertEqual(blocks, ['{"ok": 1}'])

    def test_malformed_external_json_and_timestamp_guards(self) -> None:
        """Verifies malformed external JSON and timestamps never crash."""
        # 1. Instagram single post with non-dict user/caption, non-list
        # carousel, video entry missing URL (falls back to image), string ts
        ig_single_html = (
            '<script type="application/json">'
            '{"code":"ABC","pk":"123","user":"str_user","caption":"plain",'
            '"taken_at":"1700000000","carousel_media":123,'
            '"video_versions":[{"width":720}],'
            '"image_versions2":{"candidates":[{"url":"https://img.jpg"}]}}'
            "</script>"
        )
        single = scraper.extract_instagram_single_post_from_html(
            ig_single_html, "ABC"
        )
        self.assertIsNotNone(single)
        self.assertEqual(single["username"], "")
        self.assertEqual(single["text"], "")
        self.assertEqual(single["timestamp"], 1700000000)
        self.assertEqual(single["media_urls"], ["https://img.jpg"])

        # 2. Instagram timeline with non-dict timeline, non-dict user/caption
        ig_timeline_html = (
            '<script type="application/json">'
            '{"a":{"xig_user_by_username":{"username":"u",'
            '"polaris_ordered_timeline_connection":"bad"}},'
            '"b":{"xig_user_by_username":{"username":"u",'
            '"polaris_ordered_timeline_connection":{"edges":['
            '{"node":{"pk":"²","code":"C1","user":"bad","caption":"bad",'
            '"display_uri":123}}]}}}}'
            "</script>"
        )
        timeline = scraper.extract_instagram_posts_from_html(ig_timeline_html)
        self.assertEqual(len(timeline), 1)
        self.assertEqual(timeline[0]["timestamp"], 0)
        self.assertEqual(timeline[0]["media_urls"], [])

        # 3. Threads mixed string/int/bool/unicode timestamps sort safely
        threads_html = (
            '<script type="application/json">'
            '{"thread_items":['
            '{"post":{"id":"²_1","code":"C1","taken_at":"1700000005",'
            '"user":{"username":"u"}}},'
            '{"post":{"id":"2_1","code":"C2","taken_at":1700000001,'
            '"user":{"username":"u"}}},'
            '{"post":{"id":"3_1","code":"C3","taken_at":true,'
            '"user":{"username":"u"}}},'
            '{"post":{"id":"4_1","code":"C4","taken_at":-5,'
            '"user":{"username":"u"}}},'
            '{"post":{"id":"5_1","code":"C5","taken_at":"bad",'
            '"user":{"username":"u"}}}]}'
            "</script>"
        )
        t_posts = scraper.extract_threads_posts_from_html(threads_html)
        self.assertEqual([p["code"] for p in t_posts][:2], ["C1", "C2"])
        self.assertEqual(t_posts[0]["timestamp"], 1700000005)
        self.assertEqual(scraper.common.parse_unix_timestamp(object()), 0)
        self.assertEqual(
            scraper.common.extract_single_media_url(
                {"image_versions2": {"candidates": [{"url": ""}]}}
            ),
            None,
        )

        # 4. Non-string username/full_name/caption.text and huge pk never crash
        non_str_threads = (
            '<script type="application/json">'
            '{"thread_items":[{"post":{"id":"1","code":"C1",'
            '"user":{"username":123,"full_name":["x"]},'
            '"caption":{"text":{"k":"v"}}}}]}'
            "</script>"
        )
        parsed_ns = scraper.extract_threads_posts_from_html(non_str_threads)
        self.assertEqual(parsed_ns[0]["username"], "")
        self.assertEqual(parsed_ns[0]["display_name"], "")
        self.assertEqual(parsed_ns[0]["text"], "")

        huge_pk = "9" * 400
        huge_ig_html = (
            '<script type="application/json">'
            '{"xig_user_by_username":{"username":123,"full_name":["NASA"],'
            '"polaris_ordered_timeline_connection":{"edges":[{"node":'
            f'{{"pk":"{huge_pk}","code":"C1","caption":{{"text":999}}}}'
            "}]}}}</script>"
        )
        huge_posts = scraper.extract_instagram_posts_from_html(huge_ig_html)
        self.assertEqual(len(huge_posts), 1)
        self.assertGreater(huge_posts[0]["timestamp"], 0)
        self.assertEqual(huge_posts[0]["text"], "")
        self.assertEqual(huge_posts[0]["username"], "")

        # 5. format_notification guards non-int and bool timestamps
        sub: data.SubscriptionDict = {
            "username": "u",
            "channel_id": 1,
            "server_id": 2,
            "message": "t={time} {url}",
            "mention": "",
            "include_media": False,
            "platform": "threads",
        }
        for bad_ts in (True, "1700000000", -1):
            bad_post: Any = {
                "id": "1",
                "code": "C",
                "username": "u",
                "display_name": "U",
                "text": "",
                "timestamp": bad_ts,
                "url": "https://www.threads.com/@u/post/C",
                "media_urls": [],
            }
            self.assertEqual(
                utils.format_notification(sub, bad_post, "U"),
                "t= https://www.threads.com/@u/post/C",
            )


if __name__ == "__main__":
    unittest.main()
