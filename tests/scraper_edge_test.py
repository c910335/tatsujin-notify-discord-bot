"""Edge-case and regression tests for the scraper package."""

import unittest
from unittest import mock

from playwright import async_api

import scraper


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


if __name__ == "__main__":
    unittest.main()
