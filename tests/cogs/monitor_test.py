"""Unit tests for Monitor background polling loop cog."""

# pylint: disable=protected-access,duplicate-code

import asyncio
import os
import tempfile
import time
import unittest
from unittest import mock

import aiohttp
import discord
from discord.ext import commands

import browser
import config
import data
import scraper
from cogs import monitor


class MonitorTest(unittest.IsolatedAsyncioTestCase):
    """Test cases for Monitor cog."""

    def setUp(self) -> None:
        """Sets up custom testing file paths and mock bot context."""
        self.test_dir = self.enterContext(
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "DATA_FILE",
                os.path.join(self.test_dir, "test_monitor_data.json"),
            )
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "SEEN_FILE",
                os.path.join(self.test_dir, "test_monitor_seen.json"),
            )
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "DISPLAY_NAMES_FILE",
                os.path.join(self.test_dir, "test_monitor_display_names.json"),
            )
        )
        self._real_sleep = asyncio.sleep
        self.enterContext(
            mock.patch("asyncio.sleep", new_callable=mock.AsyncMock)
        )

        # Initialize clean isolated data store
        self.db = data.DataStore()

        # Mock Bot
        self.mock_bot = mock.MagicMock(spec=commands.Bot)
        self.mock_bot.browser = mock.MagicMock()
        # Prevent loop from starting upon instantiation
        with mock.patch("discord.ext.tasks.Loop.start"):
            self.monitor_cog = monitor.Monitor(
                self.mock_bot, data_store=self.db
            )

    async def test_monitor_check_profile_new_post(self) -> None:
        """Verifies background monitor task detects and alerts on new posts."""
        self.db.add_subscription("c910335", 111, 222, "msg", "", False)
        # Initialize seen posts with an older post
        self.db.init_user_seen_posts("c910335", ["old_post_id"])

        mock_channel = mock.AsyncMock()
        self.mock_bot.get_channel.return_value = mock_channel

        mock_posts = [
            {
                "id": "new_post_id",
                "code": "NewCode",
                "username": "c910335",
                "display_name": "達人",
                "text": "New post!",
                "timestamp": 1700000000,
                "url": "https://www.threads.com/@c910335/post/NewCode",
                "media_urls": [],
            },
            {
                "id": "old_post_id",
                "code": "OldCode",
                "username": "c910335",
                "display_name": "達人",
                "text": "Old post!",
                "timestamp": 1600000000,
                "url": "https://www.threads.com/@c910335/post/OldCode",
                "media_urls": [],
            },
        ]

        with mock.patch("scraper.scrape_user_posts", return_value=mock_posts):
            await self.monitor_cog._check_profile("c910335")

        # Verify only the new post is marked seen and notified
        self.assertTrue(self.db.is_post_seen("c910335", "new_post_id"))
        mock_channel.send.assert_called_once()
        self.assertIn(
            "https://www.threads.com/@c910335/post/NewCode",
            mock_channel.send.call_args[0][0],
        )

    async def test_monitor_report_error_sends_to_admin(self) -> None:
        """Verifies report_error sends reports correctly to admin channel."""
        mock_channel = mock.AsyncMock()
        self.mock_bot.get_channel.return_value = None
        self.mock_bot.fetch_channel = mock.AsyncMock(return_value=mock_channel)

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 999):
            await self.monitor_cog.report_error("Traceback error details")

        self.mock_bot.get_channel.assert_called_once_with(999)
        self.mock_bot.fetch_channel.assert_called_once_with(999)
        mock_channel.send.assert_called_once()
        self.assertEqual(
            mock_channel.send.call_args[0][0], "Traceback error details"
        )
        self.assertEqual(
            mock_channel.send.call_args[1]["allowed_mentions"].to_dict(),
            discord.AllowedMentions.none().to_dict(),
        )

    async def test_monitor_loop_exception_reporting(self) -> None:
        """Verifies monitor loop logs and reports errors to admin channel."""
        self.db.add_subscription("c910335", 111, 222, "msg", "", False)

        # Mock check_profile to raise exception
        with mock.patch.object(
            self.monitor_cog, "_check_profile", side_effect=Exception("Crash")
        ):
            with mock.patch.object(
                self.monitor_cog, "report_error"
            ) as mock_report:
                with mock.patch.object(
                    self.monitor_cog, "before_monitor"
                ) as mock_before:
                    mock_before.return_value = None
                    # Run the Threads loop function directly
                    await self.monitor_cog.threads_loop.coro(self.monitor_cog)

        mock_report.assert_called_once()
        self.assertIn("Error scraping @c910335", mock_report.call_args[0][0])

    async def test_monitor_before_loop_ready(self) -> None:
        """Verifies monitor cog awaits bot readiness before running loop."""
        self.mock_bot.wait_until_ready = mock.AsyncMock()
        await self.monitor_cog.before_monitor()
        self.mock_bot.wait_until_ready.assert_called_once()

    async def test_monitor_check_profile_empty_and_new_user(self) -> None:
        """Verifies check_profile with no posts and new subscriptions."""
        # 1. No posts found
        with mock.patch("scraper.scrape_user_posts", return_value=[]):
            await self.monitor_cog._check_profile("c910335")
        self.assertFalse(self.db.has_seen_posts_entry("c910335"))

        # 2. Newly subscribed user (initializes seen cache without alerting)
        self.db.add_subscription("c910335", 111, 222, "msg", "", False)
        mock_posts = [
            {
                "id": "post1",
                "username": "c910335",
                "display_name": "達人",
                "text": "H",
                "timestamp": 1,
                "url": "https://url",
                "media_urls": [],
            }
        ]

        with mock.patch("scraper.scrape_user_posts", return_value=mock_posts):
            await self.monitor_cog._check_profile("c910335")

        self.assertTrue(self.db.is_post_seen("c910335", "post1"))

    async def test_monitor_send_alerts_cached_channel_and_failures(
        self,
    ) -> None:
        """Verifies _send_alerts with channel retrieval and send failures."""
        post: data.PostDict = {
            "id": "1",
            "code": "C",
            "username": "user",
            "display_name": "User",
            "text": "T",
            "timestamp": 1,
            "url": "https://url",
            "media_urls": ["https://example.com/media.jpg"],
        }
        self.db.add_subscription(
            "user", 111, 222, "msg", "", False, include_media=True
        )

        # 1. Cached channel works
        mock_channel = mock.AsyncMock()
        self.mock_bot.get_channel.return_value = mock_channel
        await self.monitor_cog._send_alerts("user", post, "User")
        mock_channel.send.assert_called_once()
        kwargs = mock_channel.send.call_args[1]
        self.assertIn("view", kwargs)
        self.assertIsNotNone(kwargs["view"])

        # 2. Fetch channel fails (DiscordException and aiohttp.ClientError)
        self.db.add_subscription(
            "user", 333, 222, "msg", "", False, include_media=False
        )
        self.mock_bot.get_channel.return_value = None
        self.mock_bot.fetch_channel = mock.AsyncMock(
            side_effect=[
                aiohttp.ClientError("Transient drop"),
                mock_channel,
            ]
        )
        mock_channel.send.reset_mock()
        await self.monitor_cog._send_alerts("user", post, "User")
        mock_channel.send.assert_called_once()

        self.db.remove_subscription("user", 333)
        self.mock_bot.fetch_channel = mock.AsyncMock(
            side_effect=discord.DiscordException("Fetch Fail")
        )
        mock_channel.send.reset_mock()
        await self.monitor_cog._send_alerts("user", post, "User")
        mock_channel.send.assert_not_called()

        # 3. Send fails
        self.mock_bot.get_channel.return_value = mock_channel
        mock_channel.send.side_effect = discord.DiscordException("Send Fail")
        # Should catch exception and log to stdout without crashing
        await self.monitor_cog._send_alerts("user", post, "User")

    async def test_monitor_report_error_cached_admin(self) -> None:
        """Verifies report_error uses cached admin channel if available."""
        mock_channel = mock.AsyncMock()
        self.mock_bot.get_channel.return_value = mock_channel
        self.mock_bot.fetch_channel = mock.AsyncMock()

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 999):
            await self.monitor_cog.report_error("Some error")

        self.mock_bot.get_channel.assert_called_once_with(999)
        self.mock_bot.fetch_channel.assert_not_called()
        mock_channel.send.assert_called_once()
        self.assertEqual(mock_channel.send.call_args[0][0], "Some error")
        self.assertEqual(
            mock_channel.send.call_args[1]["allowed_mentions"].to_dict(),
            discord.AllowedMentions.none().to_dict(),
        )

    async def test_monitor_report_error_exception_grace(self) -> None:
        """Verifies report_error handles exceptions gracefully."""
        self.mock_bot.get_channel.side_effect = discord.DiscordException(
            "Crash"
        )
        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 999):
            await self.monitor_cog.report_error("Some error")

    async def test_monitor_report_error_disabled(self) -> None:
        """Verifies report_error returns early when ADMIN_CHANNEL_ID is 0."""
        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            await self.monitor_cog.report_error("Some error")
        self.mock_bot.get_channel.assert_not_called()

    async def test_setup_monitor(self) -> None:
        """Verifies setup registers Monitor cog."""
        mock_bot = mock.MagicMock(spec=commands.Bot)
        mock_bot.add_cog = mock.AsyncMock()
        # Prevent loop from starting upon instantiation
        with mock.patch("discord.ext.tasks.Loop.start"):
            await monitor.setup(mock_bot)
        mock_bot.add_cog.assert_called_once()

    async def test_cog_unload(self) -> None:
        """Verifies cog_unload cancels all per-platform monitor loops."""
        self.monitor_cog.threads_loop = mock.MagicMock()
        self.monitor_cog.instagram_loop = mock.MagicMock()
        self.monitor_cog.youtube_loop = mock.MagicMock()
        await self.monitor_cog.cog_unload()
        self.monitor_cog.threads_loop.cancel.assert_called_once()
        self.monitor_cog.instagram_loop.cancel.assert_called_once()
        self.monitor_cog.youtube_loop.cancel.assert_called_once()

    async def test_monitor_check_profile_instagram_media_enrichment(
        self,
    ) -> None:
        """Verifies Instagram posts enrich media carousel when requested."""
        self.db.add_subscription(
            "nasa",
            111,
            222,
            "msg",
            "",
            False,
            include_media=True,
            platform="instagram",
        )
        self.db.init_user_seen_posts(
            "nasa", ["old_ig_post"], platform="instagram"
        )

        mock_channel = mock.AsyncMock()
        self.mock_bot.get_channel.return_value = mock_channel

        timeline_post: data.PostDict = {
            "id": "new_ig_post",
            "code": "DdEo7DPG8x2",
            "username": "nasa",
            "display_name": "NASA",
            "text": "IG update",
            "timestamp": 1700000000,
            "url": "https://www.instagram.com/p/DdEo7DPG8x2/",
            "media_urls": ["https://example.com/thumb.jpg"],
        }
        detailed_post: data.PostDict = {
            "id": "new_ig_post",
            "code": "DdEo7DPG8x2",
            "username": "nasa",
            "display_name": "NASA",
            "text": "IG update",
            "timestamp": 1700000000,
            "url": "https://www.instagram.com/p/DdEo7DPG8x2/",
            "media_urls": [
                "https://example.com/slide1.jpg",
                "https://example.com/slide2.jpg",
            ],
        }

        with mock.patch(
            "scraper.scrape_user_posts", return_value=[timeline_post]
        ) as mock_scrape_user:
            with mock.patch(
                "scraper.scrape_post_by_id", return_value=detailed_post
            ) as mock_scrape_post:
                await self.monitor_cog._check_profile(
                    "nasa", platform="instagram"
                )

        mock_scrape_user.assert_called_once_with(
            self.mock_bot.browser, "nasa", platform="instagram"
        )
        mock_scrape_post.assert_called_once_with(
            self.mock_bot.browser, "DdEo7DPG8x2", platform="instagram"
        )
        self.assertTrue(
            self.db.is_post_seen("nasa", "new_ig_post", platform="instagram")
        )
        mock_channel.send.assert_called_once()
        self.assertEqual(
            timeline_post["media_urls"],
            [
                "https://example.com/slide1.jpg",
                "https://example.com/slide2.jpg",
            ],
        )

    async def test_monitor_loop_iterates_all_platforms(self) -> None:
        """Verifies each platform loop iterates only its own targets."""
        self.db.add_subscription(
            "threads_user", 111, 222, "msg", "", False, platform="threads"
        )
        self.db.add_subscription(
            "ig_user", 111, 222, "msg", "", False, platform="instagram"
        )
        self.db.add_subscription(
            "yt_user", 111, 222, "msg", "", False, platform="youtube"
        )

        with mock.patch.object(
            self.monitor_cog, "_check_profile"
        ) as mock_check:
            await self.monitor_cog.threads_loop.coro(self.monitor_cog)
            mock_check.assert_called_once_with(
                "threads_user", platform=data.Platform.THREADS
            )

            mock_check.reset_mock()
            await self.monitor_cog.instagram_loop.coro(self.monitor_cog)
            mock_check.assert_called_once_with(
                "ig_user", platform=data.Platform.INSTAGRAM
            )

            mock_check.reset_mock()
            await self.monitor_cog.youtube_loop.coro(self.monitor_cog)
            mock_check.assert_called_once_with(
                "yt_user", platform=data.Platform.YOUTUBE
            )

    async def test_monitor_instagram_rate_limit_cooldown(self) -> None:
        """Verifies Instagram rate limit activates cooldown and skips checks."""
        with mock.patch.object(self.monitor_cog, "report_error") as mock_report:
            with mock.patch(
                "scraper.scrape_user_posts",
                side_effect=scraper.InstagramRateLimitError("Rate limit test"),
            ):
                await self.monitor_cog._check_profile(
                    "nasa", platform="instagram"
                )

            mock_report.assert_called_once()
            self.assertIn("Rate limit", mock_report.call_args[0][0])
            self.assertIn("15m", mock_report.call_args[0][0])
            self.assertGreater(self.monitor_cog.instagram_cooldown_until, 0)
            self.assertEqual(
                self.monitor_cog.current_instagram_cooldown, 1800.0
            )

            # Subsequent Instagram check during cooldown skips scraper entirely
            with mock.patch("scraper.scrape_user_posts") as mock_scrape_after:
                await self.monitor_cog._check_profile(
                    "nasa", platform="instagram"
                )
                mock_scrape_after.assert_not_called()

            # Second rate limit doubles cooldown to 30m
            self.monitor_cog.instagram_cooldown_until = 0.0
            mock_report.reset_mock()
            with mock.patch(
                "scraper.scrape_user_posts",
                side_effect=scraper.InstagramRateLimitError(
                    "Second rate limit"
                ),
            ):
                await self.monitor_cog._check_profile(
                    "nasa", platform="instagram"
                )
            mock_report.assert_called_once()
            self.assertIn("30m", mock_report.call_args[0][0])
            self.assertEqual(
                self.monitor_cog.current_instagram_cooldown, 3600.0
            )

            # Cooldown caps at RATE_LIMIT_MAX_COOLDOWN_SECONDS
            self.monitor_cog.current_instagram_cooldown = (
                float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS) - 100.0
            )
            self.monitor_cog.instagram_cooldown_until = 0.0
            with mock.patch(
                "scraper.scrape_user_posts",
                side_effect=scraper.InstagramRateLimitError(
                    "Capped rate limit"
                ),
            ):
                await self.monitor_cog._check_profile(
                    "nasa", platform="instagram"
                )
            self.assertEqual(
                self.monitor_cog.current_instagram_cooldown,
                float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS),
            )

            # Empty Instagram scrape does NOT reset backoff
            self.monitor_cog.instagram_cooldown_until = 0.0
            with mock.patch(
                "scraper.scrape_user_posts", return_value=[]
            ) as mock_empty:
                await self.monitor_cog._check_profile(
                    "nasa", platform="instagram"
                )
                mock_empty.assert_called_once()
                self.assertEqual(
                    self.monitor_cog.current_instagram_cooldown,
                    float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS),
                )

            # Successful non-empty Instagram scrape resets cooldown to base
            self.monitor_cog.instagram_cooldown_until = 0.0
            sample_post: data.PostDict = {
                "id": "ig_ok_1",
                "code": "OK1",
                "username": "nasa",
                "display_name": "NASA",
                "text": "hi",
                "timestamp": 1700000000,
                "url": "https://www.instagram.com/p/OK1/",
                "media_urls": [],
            }
            with mock.patch(
                "scraper.scrape_user_posts", return_value=[sample_post]
            ) as mock_success:
                await self.monitor_cog._check_profile(
                    "nasa", platform="instagram"
                )
                mock_success.assert_called_once()
                self.assertEqual(
                    self.monitor_cog.current_instagram_cooldown,
                    float(config.RATE_LIMIT_COOLDOWN_SECONDS),
                )

            # Threads check is NOT blocked by Instagram cooldown
            self.monitor_cog.instagram_cooldown_until = time.monotonic() + 3600
            with mock.patch(
                "scraper.scrape_user_posts", return_value=[]
            ) as mock_scrape_threads:
                await self.monitor_cog._check_profile(
                    "c910335", platform="threads"
                )
                mock_scrape_threads.assert_called_once()

    async def test_monitor_instagram_rate_limit_during_media_enrichment(
        self,
    ) -> None:
        """Verifies rate limit during media enrichment activates cooldown."""
        self.db.add_subscription(
            "nasa",
            111,
            222,
            "msg",
            "",
            False,
            include_media=True,
            platform="instagram",
        )
        self.db.init_user_seen_posts(
            "nasa", ["old_ig_post"], platform="instagram"
        )

        timeline_post: data.PostDict = {
            "id": "new_ig_post",
            "code": "DdEo7DPG8x2",
            "username": "nasa",
            "display_name": "NASA",
            "text": "IG update",
            "timestamp": 1700000000,
            "url": "https://www.instagram.com/p/DdEo7DPG8x2/",
            "media_urls": ["https://example.com/thumb.jpg"],
        }

        # Pre-elevated cooldown must NOT be reset before enrichment fails
        self.monitor_cog.current_instagram_cooldown = 1800.0
        with mock.patch.object(self.monitor_cog, "report_error") as mock_report:
            with mock.patch(
                "scraper.scrape_user_posts", return_value=[timeline_post]
            ):
                with mock.patch(
                    "scraper.scrape_post_by_id",
                    side_effect=scraper.InstagramRateLimitError("Enrich limit"),
                ):
                    await self.monitor_cog._check_profile(
                        "nasa", platform="instagram"
                    )

            mock_report.assert_called_once()
            self.assertIn("Enrich limit", mock_report.call_args[0][0])
            self.assertIn("30m", mock_report.call_args[0][0])
            self.assertEqual(
                self.monitor_cog.current_instagram_cooldown, 3600.0
            )
            self.assertGreater(self.monitor_cog.instagram_cooldown_until, 0)
            self.assertFalse(
                self.db.is_post_seen(
                    "nasa", "new_ig_post", platform="instagram"
                )
            )

    async def test_sleep_with_jitter(self) -> None:
        """Verifies _sleep_with_jitter calls asyncio.sleep with delay."""
        with mock.patch("asyncio.sleep") as mock_sleep:
            await self.monitor_cog._sleep_with_jitter()
            mock_sleep.assert_called_once()
            delay = mock_sleep.call_args[0][0]
            self.assertGreaterEqual(delay, config.CHECK_DELAY_SECONDS)
            self.assertLessEqual(
                delay, config.CHECK_DELAY_SECONDS + config.CHECK_JITTER_SECONDS
            )

        # Zero jitter case
        with mock.patch.object(config, "CHECK_JITTER_SECONDS", 0.0):
            with mock.patch("asyncio.sleep") as mock_sleep:
                await self.monitor_cog._sleep_with_jitter()
                mock_sleep.assert_called_once_with(config.CHECK_DELAY_SECONDS)

    async def test_monitor_loop_heartbeat_jitter(self) -> None:
        """Verifies per-platform loops sleep fixed-delay rest or cooldown."""
        for loop_obj, expected_base, expected_jitter in (
            (
                self.monitor_cog.threads_loop,
                float(config.THREADS_HEARTBEAT_DELAY_SECONDS),
                config.HEARTBEAT_JITTER_SECONDS,
            ),
            (
                self.monitor_cog.instagram_loop,
                float(config.INSTAGRAM_HEARTBEAT_DELAY_SECONDS),
                config.HEARTBEAT_JITTER_SECONDS,
            ),
            (
                self.monitor_cog.youtube_loop,
                float(config.YOUTUBE_HEARTBEAT_DELAY_SECONDS),
                min(
                    config.HEARTBEAT_JITTER_SECONDS,
                    float(config.YOUTUBE_HEARTBEAT_DELAY_SECONDS) / 4.0,
                ),
            ),
        ):
            with mock.patch(
                "asyncio.sleep", new_callable=mock.AsyncMock
            ) as sleep:
                await loop_obj.coro(self.monitor_cog)
                sleep.assert_awaited_once()
                rest_sec = sleep.call_args[0][0]
                self.assertGreaterEqual(
                    rest_sec, expected_base - expected_jitter
                )
                self.assertLessEqual(rest_sec, expected_base + expected_jitter)

            with mock.patch.object(config, "HEARTBEAT_JITTER_SECONDS", 0.0):
                with mock.patch(
                    "asyncio.sleep", new_callable=mock.AsyncMock
                ) as sleep:
                    await loop_obj.coro(self.monitor_cog)
                    sleep.assert_awaited_once_with(expected_base)

        # Active cooldown at cycle start sleeps remaining cooldown without logs
        self.db.add_subscription("t1", 111, 222, "m", "", False)
        self.db.add_subscription("t2", 111, 222, "m", "", False)
        self.monitor_cog.threads_cooldown_until = time.monotonic() + 600.0
        with (
            mock.patch.object(self.monitor_cog, "_check_profile") as mock_check,
            mock.patch("asyncio.sleep", new_callable=mock.AsyncMock) as sleep,
            mock.patch("builtins.print") as mock_print,
        ):
            await self.monitor_cog.threads_loop.coro(self.monitor_cog)
        mock_check.assert_not_called()
        mock_print.assert_not_called()
        sleep.assert_awaited_once()
        self.assertGreater(sleep.call_args[0][0], 590.0)

        # Mid-cycle Instagram rate limit breaks remaining targets and sleeps
        # max(rest, cooldown): 1st hit (900s < 1200s) keeps normal ~1200s rest;
        # 2nd hit (1800s > 1200s) sleeps ~1800s.
        self.db.add_subscription(
            "ig1", 111, 222, "m", "", False, platform="instagram"
        )
        self.db.add_subscription(
            "ig2", 111, 222, "m", "", False, platform="instagram"
        )
        with (
            mock.patch(
                "scraper.scrape_user_posts",
                side_effect=scraper.InstagramRateLimitError("limit"),
            ) as mock_scrape,
            mock.patch.object(self.monitor_cog, "report_error"),
            mock.patch("asyncio.sleep", new_callable=mock.AsyncMock) as sleep,
        ):
            await self.monitor_cog.instagram_loop.coro(self.monitor_cog)
            mock_scrape.assert_called_once_with(
                self.mock_bot.browser, "ig1", platform=data.Platform.INSTAGRAM
            )
            self.assertGreaterEqual(
                sleep.call_args[0][0],
                config.INSTAGRAM_HEARTBEAT_DELAY_SECONDS
                - config.HEARTBEAT_JITTER_SECONDS,
            )

            self.monitor_cog.instagram_cooldown_until = 0.0
            mock_scrape.reset_mock()
            sleep.reset_mock()
            await self.monitor_cog.instagram_loop.coro(self.monitor_cog)
            mock_scrape.assert_called_once()
            self.assertGreater(sleep.call_args[0][0], 1790.0)

    async def test_playwright_lock_serializes_meta_not_youtube(self) -> None:
        """Verifies Browser.page_lock serializes Meta without blocking YT."""
        events: list[str] = []
        entered_threads = asyncio.Event()
        release_threads = asyncio.Event()

        real_browser = browser.Browser(
            storage_state_path=os.path.join(self.test_dir, "state.json")
        )
        mock_page = mock.MagicMock()
        mock_page.goto = mock.AsyncMock(return_value=mock.MagicMock(status=200))
        mock_page.close = mock.AsyncMock()
        mock_ctx = mock.MagicMock()
        mock_ctx.__aenter__ = mock.AsyncMock(return_value=mock_ctx)
        mock_ctx.__aexit__ = mock.AsyncMock(return_value=None)
        mock_ctx.new_page = mock.AsyncMock(return_value=mock_page)
        mock_ctx.storage_state = mock.AsyncMock(return_value={})
        real_browser.new_context = mock.AsyncMock(return_value=mock_ctx)
        self.mock_bot.browser = real_browser

        async def _fake_scrape(
            browser_inst: browser.Browser,
            username: str,
            platform: str = "threads",
        ) -> list[data.PostDict]:
            async with scraper.open_page(browser_inst, f"https://{platform}"):
                events.append(f"start:{platform}:{username}")
                if platform == "threads":
                    entered_threads.set()
                    await release_threads.wait()
                events.append(f"end:{platform}:{username}")
            return []

        async def _fake_yt(_username: str) -> dict[str, list[data.PostDict]]:
            await self._real_sleep(0)
            events.append("yt:ran")
            return {"live": [], "scheduled": [], "ended": []}

        with (
            mock.patch("scraper.scrape_user_posts", side_effect=_fake_scrape),
            mock.patch("scraper.scrape_youtube_streams", side_effect=_fake_yt),
        ):
            t_task = asyncio.create_task(
                self.monitor_cog._check_profile("u1", platform="threads")
            )
            await entered_threads.wait()
            ig_task = asyncio.create_task(
                self.monitor_cog._check_profile("nasa", platform="instagram")
            )
            await self._real_sleep(0)
            self.assertTrue(real_browser.page_lock.locked())
            # YouTube runs immediately even while Threads holds page_lock
            await self.monitor_cog._check_profile("yt1", platform="youtube")
            self.assertIn("yt:ran", events)
            self.assertNotIn("start:instagram:nasa", events)
            release_threads.set()
            await asyncio.gather(t_task, ig_task)
        self.assertLess(
            events.index("end:threads:u1"),
            events.index("start:instagram:nasa"),
        )

    async def test_monitor_toctou_unsubscribe_and_pruning(self) -> None:
        """Verifies unsubscribe race safety and error truncation."""
        self.db.add_subscription(
            "active_ig", 111, 222, "msg", "", False, platform="instagram"
        )
        with mock.patch.object(
            self.monitor_cog, "_check_profile", side_effect=Exception("Boom")
        ):
            with mock.patch.object(
                self.monitor_cog, "report_error"
            ) as mock_report:
                await self.monitor_cog.instagram_loop.coro(self.monitor_cog)
        self.assertIn(
            "Error scraping Instagram @active_ig",
            mock_report.call_args[0][0],
        )

        # Unsubscribe during post enrichment stops alert & seen_posts write
        self.db.add_subscription(
            "nasa",
            111,
            222,
            "msg",
            "",
            False,
            include_media=True,
            platform="instagram",
        )
        self.db.init_user_seen_posts("nasa", ["old"], platform="instagram")
        post1: data.PostDict = {
            "id": "p_new_1",
            "code": "C1",
            "username": "nasa",
            "display_name": "NASA",
            "text": "t",
            "timestamp": 2,
            "url": "https://www.instagram.com/p/C1/",
            "media_urls": ["https://a.jpg"],
        }
        post2: data.PostDict = {**post1, "id": "p_new_2", "code": "C2"}

        async def _enrich_and_unsub(*_args: object, **_kwargs: object) -> None:
            self.db.remove_subscription("nasa", 111, platform="instagram")
            return None

        with mock.patch(
            "scraper.scrape_user_posts", return_value=[post2, post1]
        ):
            with mock.patch(
                "scraper.scrape_post_by_id", side_effect=_enrich_and_unsub
            ):
                await self.monitor_cog._check_profile(
                    "nasa", platform="instagram"
                )
        self.assertFalse(
            self.db.has_seen_posts_entry("nasa", platform="instagram")
        )

        # Unsubscribe during _send_alerts prevents orphaned seen_posts entry
        self.db.add_subscription("u2", 111, 222, "msg", "", False)
        self.db.init_user_seen_posts("u2", ["old"])

        async def _send_and_unsub(*_args: object, **_kwargs: object) -> None:
            self.db.remove_subscription("u2", 111)

        with mock.patch(
            "scraper.scrape_user_posts", return_value=[post2, post1]
        ):
            with mock.patch.object(
                self.monitor_cog, "_send_alerts", side_effect=_send_and_unsub
            ) as mock_send:
                await self.monitor_cog._check_profile("u2")
        self.assertEqual(mock_send.call_count, 1)
        self.assertFalse(self.db.has_seen_posts_entry("u2"))

        # Unsubscribe between two new posts breaks on loop re-check
        self.db.add_subscription("u3", 111, 222, "msg", "", False)
        self.db.init_user_seen_posts("u3", ["old"])
        self.db.add_subscription("u3", 333, 222, "msg", "", False)

        def _remove_after_mark(
            username: str, post_id: str, platform: str = "threads"
        ) -> None:
            orig_mark(username, post_id, platform=platform)
            self.db.remove_subscription("u3", 111)
            self.db.remove_subscription("u3", 333)

        orig_mark = self.db.mark_post_seen
        with mock.patch(
            "scraper.scrape_user_posts", return_value=[post2, post1]
        ):
            with mock.patch.object(
                self.monitor_cog, "_send_alerts", new_callable=mock.AsyncMock
            ) as mock_send_u3:
                with mock.patch.object(
                    self.db, "mark_post_seen", side_effect=_remove_after_mark
                ):
                    await self.monitor_cog._check_profile("u3")
        self.assertEqual(mock_send_u3.call_count, 1)

        # report_error truncates messages > 2000 chars
        mock_channel = mock.AsyncMock()
        self.mock_bot.get_channel.return_value = mock_channel
        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 999):
            await self.monitor_cog.report_error("E" * 2500)
        self.assertEqual(len(mock_channel.send.call_args[0][0]), 2000)


if __name__ == "__main__":
    unittest.main()
