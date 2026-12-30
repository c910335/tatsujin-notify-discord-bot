"""Unit tests for HTTP 429 and Threads rate-limit handling."""

# pylint: disable=protected-access

import os
import tempfile
import unittest
from unittest import mock

import discord

import config
import data
import scraper
from cogs import commands, monitor


def _make_mock_browser(
    status: int = 200,
    url: str | None = "https://www.threads.com/@pumashen",
) -> tuple[mock.MagicMock, mock.MagicMock, mock.MagicMock]:
    """Builds mocked Browser, context, and Page with controlled goto status."""
    mock_browser = mock.MagicMock()
    mock_context = mock.AsyncMock()
    mock_page = mock.AsyncMock()

    mock_browser.new_context = mock.AsyncMock(return_value=mock_context)
    mock_browser.save_storage_state = mock.AsyncMock()
    mock_context.__aenter__ = mock.AsyncMock(return_value=mock_context)
    mock_context.__aexit__ = mock.AsyncMock(return_value=False)
    mock_context.new_page = mock.AsyncMock(return_value=mock_page)

    nav_resp = mock.MagicMock()
    nav_resp.status = status
    mock_page.goto = mock.AsyncMock(return_value=nav_resp)
    mock_page.url = url
    mock_page.content = mock.AsyncMock(return_value="<html></html>")
    mock_page.close = mock.AsyncMock()
    return mock_browser, mock_context, mock_page


class RateLimitTest(unittest.IsolatedAsyncioTestCase):
    """Tests HTTP 429 detection, Threads login walls, and command handling."""

    async def test_threads_http_429_raises_and_skips_storage_save(
        self,
    ) -> None:
        """Verifies HTTP 429 raises ThreadsRateLimitError without saving."""
        mock_browser, _, mock_page = _make_mock_browser(status=429)

        with self.assertRaises(scraper.ThreadsRateLimitError) as ctx:
            await scraper.scrape_user_posts(
                mock_browser, "pumashen", platform=data.Platform.THREADS
            )
        self.assertIn("429", str(ctx.exception))
        mock_browser.save_storage_state.assert_not_called()
        mock_page.close.assert_awaited_once()
        mock_page.wait_for_selector.assert_not_called()

        mock_browser2, _, mock_page2 = _make_mock_browser(
            status=429, url="https://www.threads.com/post/DH_eOgcSUww"
        )
        with self.assertRaises(scraper.ThreadsRateLimitError):
            await scraper.scrape_post_by_id(
                mock_browser2, "DH_eOgcSUww", platform=data.Platform.THREADS
            )
        mock_page2.close.assert_awaited_once()

    async def test_threads_login_redirect_detection(self) -> None:
        """Verifies plain login redirects skip while is_from_rle raises."""
        # Plain /login redirect (banned/private/nonexistent account) returns []
        # immediately without triggering global backoff or waiting for selectors
        for plain_login_url in (
            "https://www.threads.com/login/?next=https%3A%2F%2Fwww.threads.com%2F%40banned%2F",
            "https://www.threads.net/accounts/login?next=%2F%40private",
            "https://www.threads.com/login/?next=https%3A%2F%2Fwww.threads.com%2F%40is_from_rle%2F",
        ):
            mock_browser, _, mock_page = _make_mock_browser(
                status=200, url=plain_login_url
            )
            posts = await scraper.scrape_threads_user_posts(
                mock_browser, "banned"
            )
            self.assertEqual(posts, [])
            mock_page.wait_for_selector.assert_not_called()
            mock_browser.save_storage_state.assert_not_called()
            mock_page.close.assert_awaited_once()

        # Rate-limit login redirect (is_from_rle) raises ThreadsRateLimitError
        mock_browser, _, mock_page = _make_mock_browser(
            status=200,
            url="https://www.threads.com/login/?next=%2F%40pumashen&is_from_rle",
        )
        with self.assertRaises(scraper.ThreadsRateLimitError):
            await scraper.scrape_threads_user_posts(mock_browser, "pumashen")
        mock_browser.save_storage_state.assert_not_called()
        mock_page.close.assert_awaited_once()

        # Non-string / empty / profile handle '@login' do not false-trigger
        for safe_url in ("", None, "https://www.threads.com/@login"):
            mock_browser, _, _ = _make_mock_browser(status=200, url=safe_url)
            with mock.patch("scraper.common.wait_for_posts", mock.AsyncMock()):
                with mock.patch(
                    "scraper.common.dismiss_login_modal", mock.AsyncMock()
                ):
                    with mock.patch(
                        "scraper.threads._extract_posts_with_retry",
                        mock.AsyncMock(return_value=[]),
                    ):
                        posts = await scraper.scrape_threads_user_posts(
                            mock_browser, "login"
                        )
            self.assertEqual(posts, [])

        # Post-domcontentloaded SPA redirect: is_from_rle raises, plain skips
        for spa_url, should_raise in (
            ("https://www.threads.com/login/?is_from_rle", True),
            ("https://www.threads.com/login/?next=%2F%40banned", False),
        ):
            mock_browser, _, mock_page = _make_mock_browser(
                status=200, url="https://www.threads.com/@pumashen"
            )

            async def _redirect_during_wait(
                _page: object, target_url: str = spa_url
            ) -> None:
                mock_page.url = target_url

            with (
                mock.patch(
                    "scraper.common.wait_for_posts",
                    side_effect=_redirect_during_wait,
                ),
                mock.patch(
                    "scraper.common.dismiss_login_modal", mock.AsyncMock()
                ),
                mock.patch(
                    "scraper.threads._extract_posts_with_retry",
                    mock.AsyncMock(return_value=[]),
                ),
            ):
                if should_raise:
                    with self.assertRaises(scraper.ThreadsRateLimitError):
                        await scraper.scrape_threads_user_posts(
                            mock_browser, "pumashen"
                        )
                    mock_browser.save_storage_state.assert_not_called()
                else:
                    posts = await scraper.scrape_threads_user_posts(
                        mock_browser, "pumashen"
                    )
                    self.assertEqual(posts, [])
            mock_page.close.assert_awaited_once()

    async def test_instagram_http_429_raises_instagram_rate_limit(
        self,
    ) -> None:
        """Verifies HTTP 429 on Instagram raises InstagramRateLimitError."""
        mock_browser, _, mock_page = _make_mock_browser(
            status=429, url="https://www.instagram.com/nasa/"
        )
        with self.assertRaises(scraper.InstagramRateLimitError) as ctx:
            await scraper.scrape_instagram_user_posts(mock_browser, "nasa")
        self.assertIn("429", str(ctx.exception))
        mock_browser.save_storage_state.assert_not_called()
        mock_page.close.assert_awaited_once()

    async def test_instagram_login_redirect_parsing_and_post_scroll(
        self,
    ) -> None:
        """Verifies IG login redirect avoids handle false-positives."""
        # Username containing 'is_from_rle' must NOT trigger rate limit
        mock_browser, _, _ = _make_mock_browser(
            status=200, url="https://www.instagram.com/is_from_rle/"
        )
        posts = await scraper.scrape_instagram_user_posts(
            mock_browser, "is_from_rle"
        )
        self.assertEqual(posts, [])
        mock_browser.save_storage_state.assert_awaited_once()

        # Empty / None page.url handled safely
        mock_browser_empty, _, _ = _make_mock_browser(status=200, url=None)
        self.assertEqual(
            await scraper.scrape_instagram_user_posts(
                mock_browser_empty, "nasa"
            ),
            [],
        )

        # /accounts/login without trailing slash triggers rate limit
        for bad_url in (
            "https://www.instagram.com/accounts/login?next=%2Fnasa%2F",
            "https://www.instagram.com/nasa/?is_from_rle=1",
        ):
            mock_browser2, _, _ = _make_mock_browser(status=200, url=bad_url)
            with self.assertRaises(scraper.InstagramRateLimitError):
                await scraper.scrape_instagram_user_posts(mock_browser2, "nasa")
            mock_browser2.save_storage_state.assert_not_called()

        # Post-scroll client-side redirect to /accounts/login triggers error
        mock_browser3, _, mock_page3 = _make_mock_browser(
            status=200, url="https://www.instagram.com/nasa/"
        )

        async def _redirect_on_scroll(_js: str) -> None:
            mock_page3.url = "https://www.instagram.com/accounts/login?next=/"

        mock_page3.evaluate = mock.AsyncMock(side_effect=_redirect_on_scroll)
        with self.assertRaises(scraper.InstagramRateLimitError):
            await scraper.scrape_instagram_user_posts(mock_browser3, "nasa")
        mock_browser3.save_storage_state.assert_not_called()

    async def test_commands_handle_threads_rate_limit_error(self) -> None:
        """Verifies /test and /post report Threads rate limits cleanly."""
        with tempfile.TemporaryDirectory() as test_dir:
            with (
                mock.patch.object(
                    data.DataStore,
                    "DATA_FILE",
                    os.path.join(test_dir, "data.json"),
                ),
                mock.patch.object(
                    data.DataStore,
                    "SEEN_FILE",
                    os.path.join(test_dir, "seen.json"),
                ),
                mock.patch.object(
                    data.DataStore,
                    "DISPLAY_NAMES_FILE",
                    os.path.join(test_dir, "names.json"),
                ),
                mock.patch.object(config, "ADMIN_CHANNEL_ID", 0),
            ):
                db = data.DataStore()
                db.add_subscription("pumashen", 111, 222, "{url}", "", False)
                mock_bot = mock.MagicMock()
                mock_bot.browser = mock.MagicMock()
                cog = commands.Commands(mock_bot, data_store=db)

                interaction = mock.MagicMock(spec=discord.Interaction)
                interaction.channel_id = 111
                interaction.guild_id = 222
                interaction.user.name = "admin"
                interaction.user.mention = "<@1>"
                interaction.command.name = "test"
                interaction.response = mock.MagicMock()
                interaction.response.defer = mock.AsyncMock()
                interaction.followup = mock.MagicMock()
                interaction.followup.send = mock.AsyncMock()

                with mock.patch(
                    "scraper.scrape_user_posts",
                    side_effect=scraper.ThreadsRateLimitError("HTTP 429"),
                ):
                    await cog.test_notify.callback(
                        cog, interaction, "pumashen", True
                    )
                self.assertIn(
                    "Threads is currently rate-limiting access",
                    interaction.followup.send.call_args[0][0],
                )

                interaction.followup.send.reset_mock()
                interaction.command.name = "post"
                with mock.patch(
                    "scraper.scrape_post_by_id",
                    side_effect=scraper.ThreadsRateLimitError("HTTP 429"),
                ):
                    await cog.test_post.callback(
                        cog,
                        interaction=interaction,
                        post_id="DH_eOgcSUww",
                        message="{url}",
                        silent=True,
                    )
                self.assertIn(
                    "Threads is currently rate-limiting access",
                    interaction.followup.send.call_args[0][0],
                )

    async def test_monitor_threads_rate_limit_backoff(self) -> None:
        """Verifies Threads rate-limit exponential backoff and recovery."""
        with tempfile.TemporaryDirectory() as test_dir:
            with (
                mock.patch.object(
                    data.DataStore,
                    "DATA_FILE",
                    os.path.join(test_dir, "data.json"),
                ),
                mock.patch.object(
                    data.DataStore,
                    "SEEN_FILE",
                    os.path.join(test_dir, "seen.json"),
                ),
                mock.patch.object(
                    data.DataStore,
                    "DISPLAY_NAMES_FILE",
                    os.path.join(test_dir, "names.json"),
                ),
                mock.patch("asyncio.sleep", new_callable=mock.AsyncMock),
                mock.patch("discord.ext.tasks.Loop.start"),
            ):
                db = data.DataStore()
                db.add_subscription(
                    "pumashen", 111, 222, "msg", "", False, platform="threads"
                )
                mock_bot = mock.MagicMock()
                mock_bot.browser = mock.MagicMock()
                mon = monitor.Monitor(mock_bot, data_store=db)

                with mock.patch.object(mon, "report_error") as mock_report:
                    # 1. First HTTP 429 triggers base cooldown and doubles next
                    with mock.patch(
                        "scraper.scrape_user_posts",
                        side_effect=scraper.ThreadsRateLimitError("HTTP 429"),
                    ):
                        await mon._check_profile("pumashen", platform="threads")
                    mock_report.assert_called_once()
                    self.assertIn(
                        "Threads Anti-Bot", mock_report.call_args[0][0]
                    )
                    self.assertGreater(mon.threads_cooldown_until, 0)
                    self.assertEqual(
                        mon.current_threads_cooldown,
                        float(config.RATE_LIMIT_COOLDOWN_SECONDS) * 2.0,
                    )

                    # 2. Subsequent Threads check skipped while cooldown active
                    with mock.patch("scraper.scrape_user_posts") as mock_scrape:
                        await mon._check_profile("pumashen", platform="threads")
                        mock_scrape.assert_not_called()

                    # 3. Instagram check is NOT blocked by Threads cooldown
                    with mock.patch(
                        "scraper.scrape_user_posts", return_value=[]
                    ) as mock_ig:
                        await mon._check_profile("nasa", platform="instagram")
                        mock_ig.assert_called_once()

                    # 4. Empty Threads scrape does NOT reset backoff
                    mon.threads_cooldown_until = 0.0
                    with mock.patch(
                        "scraper.scrape_user_posts", return_value=[]
                    ) as mock_empty:
                        await mon._check_profile("pumashen", platform="threads")
                        mock_empty.assert_called_once()
                        self.assertEqual(
                            mon.current_threads_cooldown,
                            float(config.RATE_LIMIT_COOLDOWN_SECONDS) * 2.0,
                        )

                    # 5. Repeated rate limits cap at RATE_LIMIT_MAX_COOLDOWN
                    mon.threads_cooldown_until = 0.0
                    mon.current_threads_cooldown = (
                        float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS) + 100.0
                    )
                    with mock.patch(
                        "scraper.scrape_user_posts",
                        side_effect=scraper.ThreadsRateLimitError("HTTP 429"),
                    ):
                        await mon._check_profile("pumashen", platform="threads")
                    self.assertEqual(
                        mon.current_threads_cooldown,
                        float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS),
                    )

                    # 6. Non-empty Threads scrape resets backoff to base
                    mon.threads_cooldown_until = 0.0
                    sample_post: data.PostDict = {
                        "id": "th_ok_1",
                        "code": "OK1",
                        "username": "pumashen",
                        "display_name": "Puma",
                        "text": "hi",
                        "timestamp": 1700000000,
                        "url": "https://www.threads.com/@pumashen/post/OK1",
                        "media_urls": [],
                    }
                    with mock.patch(
                        "scraper.scrape_user_posts", return_value=[sample_post]
                    ):
                        await mon._check_profile("pumashen", platform="threads")
                    self.assertEqual(
                        mon.current_threads_cooldown,
                        float(config.RATE_LIMIT_COOLDOWN_SECONDS),
                    )


if __name__ == "__main__":
    unittest.main()
