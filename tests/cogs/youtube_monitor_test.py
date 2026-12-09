"""Unit tests for YouTube live and scheduled stream monitoring."""

# pylint: disable=protected-access,duplicate-code

import os
import tempfile
import unittest
from unittest import mock

import data
import scraper
from cogs import monitor


class TestMonitorYouTube(unittest.IsolatedAsyncioTestCase):
    """Tests for YouTube live and scheduled stream monitoring lifecycle."""

    async def asyncSetUp(self) -> None:
        """Sets up an isolated Monitor cog and temporary DataStore."""
        self.test_dir = self.enterContext(
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "DATA_FILE",
                os.path.join(self.test_dir, "yt_monitor_data.json"),
            )
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "SEEN_FILE",
                os.path.join(self.test_dir, "yt_monitor_seen.json"),
            )
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "DISPLAY_NAMES_FILE",
                os.path.join(self.test_dir, "yt_monitor_display_names.json"),
            )
        )
        self.enterContext(
            mock.patch("asyncio.sleep", new_callable=mock.AsyncMock)
        )

        self.db = data.DataStore()
        self.db.subscriptions = []
        self.db.seen_posts = {}
        self.db.display_names = {}

        self.mock_bot = mock.MagicMock()
        self.mock_bot.browser = mock.MagicMock()
        self.mock_bot.wait_until_ready = mock.AsyncMock()
        self.monitor_cog = monitor.Monitor(self.mock_bot, data_store=self.db)
        self.monitor_cog.monitor_loop.cancel()

    async def asyncTearDown(self) -> None:
        """Cancels monitor loop after test."""
        self.monitor_cog.monitor_loop.cancel()

    async def test_monitor_youtube_offline_then_goes_live(self) -> None:
        """Verifies offline YouTube target seeds empty cache then alerts."""
        self.db.add_subscription(
            "pekora",
            111,
            222,
            "{name} 於 {time} 開台啦！{text} {url}",
            "",
            False,
            include_media=True,
            platform="youtube",
        )
        mock_channel = mock.AsyncMock()
        self.mock_bot.get_channel.return_value = mock_channel

        # Poll 1: channel is offline (only ended VOD exists) -> seeds []
        ended_vod: data.PostDict = {
            "id": "yt_ended_1",
            "code": "yt_ended_1",
            "username": "pekora",
            "display_name": "Pekora Ch.",
            "text": "Yesterday's VOD",
            "timestamp": 0,
            "url": "https://youtu.be/yt_ended_1",
            "media_urls": ["https://i.ytimg.com/vi/yt_ended_1/hq720.jpg"],
        }
        offline_streams: dict[str, list[data.PostDict]] = {
            "live": [],
            "scheduled": [],
            "ended": [ended_vod],
        }
        with mock.patch(
            "scraper.scrape_youtube_streams", return_value=offline_streams
        ):
            await self.monitor_cog._check_profile("pekora", platform="youtube")
        self.assertTrue(
            self.db.has_seen_posts_entry(
                "pekora", platform="youtube", event_type="live"
            )
        )
        self.assertNotIn("youtube:ended:pekora", self.db.seen_posts)
        self.assertFalse(
            self.db.is_post_seen(
                "pekora", "yt_ended_1", platform="youtube", event_type="live"
            )
        )
        self.assertNotIn("youtube:pekora", self.db.display_names)
        mock_channel.send.assert_not_called()

        # Poll 2: still offline with a new ended VOD -> never notifies VODs
        ended_vod2: data.PostDict = {
            **ended_vod,
            "id": "yt_ended_2",
            "code": "yt_ended_2",
        }
        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={
                "live": [],
                "scheduled": [],
                "ended": [ended_vod2, ended_vod],
            },
        ):
            await self.monitor_cog._check_profile("pekora", platform="youtube")
        mock_channel.send.assert_not_called()
        self.assertNotIn("youtube:ended:pekora", self.db.seen_posts)
        self.assertFalse(
            self.db.is_post_seen(
                "pekora", "yt_ended_2", platform="youtube", event_type="live"
            )
        )

        # Poll 3: channel goes live -> enriches via watch page and notifies
        live_stream: data.PostDict = {
            "id": "yt_live_1",
            "code": "yt_live_1",
            "username": "pekora",
            "display_name": "Pekora Ch.",
            "text": "Minecraft Live!",
            "timestamp": 0,
            "url": "https://youtu.be/yt_live_1",
            "media_urls": ["https://i.ytimg.com/vi/yt_live_1/hq720.jpg"],
        }
        enriched_live: data.PostDict = {
            **live_stream,
            "timestamp": 1798600000,
            "media_urls": [
                "https://i.ytimg.com/vi/yt_live_1/maxresdefault.jpg"
            ],
        }
        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={
                "live": [live_stream],
                "scheduled": [],
                "ended": [ended_vod],
            },
        ):
            with mock.patch(
                "scraper.youtube.scrape_youtube_post_by_id",
                return_value=enriched_live,
            ):
                await self.monitor_cog._check_profile(
                    "pekora", platform="youtube"
                )
        mock_channel.send.assert_called_once()
        sent_view = mock_channel.send.call_args[1]["view"]
        text_item, gallery_item = sent_view.children
        self.assertIn("<t:1798600000:F>", text_item.content)
        self.assertEqual(
            [item.media.url for item in gallery_item.items],
            ["https://i.ytimg.com/vi/yt_live_1/maxresdefault.jpg"],
        )
        self.assertTrue(
            self.db.is_post_seen(
                "pekora", "yt_live_1", platform="youtube", event_type="live"
            )
        )
        self.assertNotIn("youtube:ended:pekora", self.db.seen_posts)

        # Unsubscribed YouTube target returning empty does not seed cache
        with mock.patch(
            "scraper.scrape_youtube_streams", return_value=offline_streams
        ):
            await self.monitor_cog._check_profile(
                "unsub_yt", platform="youtube"
            )
        self.assertFalse(
            self.db.has_seen_posts_entry(
                "unsub_yt", platform="youtube", event_type="live"
            )
        )

        # Error reporting formats YouTube display name properly
        with mock.patch.object(
            self.monitor_cog,
            "_check_profile",
            side_effect=scraper.YouTubeScrapeError("HTTP 503"),
        ):
            with mock.patch.object(
                self.monitor_cog, "report_error"
            ) as mock_report:
                with mock.patch.object(
                    self.monitor_cog, "before_monitor", return_value=None
                ):
                    await self.monitor_cog.monitor_loop.coro(self.monitor_cog)
        self.assertIn(
            "Error scraping YouTube @pekora",
            mock_report.call_args[0][0],
        )

    async def test_monitor_youtube_scheduled_and_live_lifecycle(self) -> None:
        """Verifies scheduled stream enrichment, non-blocking live, & races."""
        self.db.add_subscription(
            "holo",
            111,
            222,
            "{name} 預定 {time} 開台：{text} {url}",
            "",
            False,
            include_media=False,
            platform="youtube",
            event_type="scheduled",
        )
        self.db.add_subscription(
            "holo",
            111,
            222,
            "{name} 開台了！{text} {url}",
            "",
            False,
            include_media=False,
            platform="youtube",
            event_type="live",
        )
        mock_channel = mock.AsyncMock()
        self.mock_bot.get_channel.return_value = mock_channel

        freechat: data.PostDict = {
            "id": "freechat1",
            "code": "freechat1",
            "username": "holo",
            "display_name": "hololive",
            "text": "FreeChat 2027",
            "timestamp": 0,
            "url": "https://youtu.be/freechat1",
            "media_urls": [],
        }
        # Poll 1: seeds existing FreeChat waiting room without notifying
        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={"live": [], "scheduled": [freechat]},
        ):
            await self.monitor_cog._check_profile("holo", platform="youtube")
        mock_channel.send.assert_not_called()
        self.assertTrue(
            self.db.is_post_seen(
                "holo", "freechat1", platform="youtube", event_type="scheduled"
            )
        )

        # Poll 2: one real scheduled stream + one false-positive candidate
        sched_new: data.PostDict = {
            "id": "sched_ok",
            "code": "sched_ok",
            "username": "holo",
            "display_name": "hololive",
            "text": "Countdown",
            "timestamp": 0,
            "url": "https://youtu.be/sched_ok",
            "media_urls": ["https://img/cand.jpg"],
        }
        sched_fp: data.PostDict = {
            **sched_new,
            "id": "sched_fp",
            "code": "sched_fp",
        }
        verified_ok: data.PostDict = {
            **sched_new,
            "timestamp": 1798698600,
            "media_urls": ["https://img/max.jpg"],
        }

        async def _verify(vid: str) -> data.PostDict | None:
            return verified_ok if vid == "sched_ok" else None

        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={"live": [], "scheduled": [sched_fp, sched_new]},
        ):
            with mock.patch(
                "scraper.scrape_youtube_upcoming_post_by_id",
                side_effect=_verify,
            ):
                await self.monitor_cog._check_profile(
                    "holo", platform="youtube"
                )
        mock_channel.send.assert_called_once()
        sent_msg = mock_channel.send.call_args[0][0]
        self.assertIn("<t:1798698600:F>", sent_msg)
        self.assertIn("https://youtu.be/sched_ok", sent_msg)
        self.assertTrue(
            self.db.is_post_seen(
                "holo", "sched_fp", platform="youtube", event_type="scheduled"
            )
        )

        # Poll 3: sched_ok goes live -> still notifies live subscription even
        # when optional watch-page enrichment fails!
        mock_channel.send.reset_mock()
        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={"live": [sched_new], "scheduled": [freechat]},
        ):
            with mock.patch(
                "scraper.youtube.scrape_youtube_post_by_id",
                side_effect=scraper.YouTubeScrapeError("HTTP 503"),
            ):
                await self.monitor_cog._check_profile(
                    "holo", platform="youtube"
                )
        mock_channel.send.assert_called_once()
        self.assertIn("開台了", mock_channel.send.call_args[0][0])

    async def test_monitor_youtube_toctou_unsubscribe_guards(self) -> None:
        """Verifies TOCTOU unsubscribe guards across scheduled enrichment."""
        self.db.add_subscription(
            "race_yt",
            111,
            222,
            "{url}",
            "",
            False,
            platform="youtube",
            event_type="scheduled",
        )
        self.db.init_user_seen_posts(
            "race_yt", [], platform="youtube", event_type="scheduled"
        )
        item1: data.PostDict = {
            "id": "r1",
            "code": "r1",
            "username": "race_yt",
            "display_name": "Race",
            "text": "T",
            "timestamp": 0,
            "url": "https://youtu.be/r1",
            "media_urls": [],
        }
        item2: data.PostDict = {**item1, "id": "r2", "code": "r2"}

        # 1. Unsubscribe while verifying returns None -> does not mark seen
        async def _unsub_none(_vid: str) -> None:
            self.db.remove_subscription(
                "race_yt", 111, platform="youtube", event_type="scheduled"
            )
            return None

        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={"live": [], "scheduled": [item2, item1]},
        ):
            with mock.patch(
                "scraper.scrape_youtube_upcoming_post_by_id",
                side_effect=_unsub_none,
            ):
                await self.monitor_cog._check_profile(
                    "race_yt", platform="youtube"
                )
        self.assertFalse(
            self.db.has_seen_posts_entry(
                "race_yt", platform="youtube", event_type="scheduled"
            )
        )

        # 2. Unsubscribe while verifying returns valid post -> skips alert
        self.db.add_subscription(
            "race_yt",
            111,
            222,
            "{url}",
            "",
            False,
            platform="youtube",
            event_type="scheduled",
        )
        self.db.init_user_seen_posts(
            "race_yt", [], platform="youtube", event_type="scheduled"
        )

        async def _unsub_valid(_vid: str) -> data.PostDict:
            self.db.remove_subscription(
                "race_yt", 111, platform="youtube", event_type="scheduled"
            )
            return {**item1, "timestamp": 1798698600}

        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={"live": [], "scheduled": [item1]},
        ):
            with mock.patch(
                "scraper.scrape_youtube_upcoming_post_by_id",
                side_effect=_unsub_valid,
            ):
                with mock.patch.object(
                    self.monitor_cog,
                    "_send_alerts",
                    new_callable=mock.AsyncMock,
                ) as mock_send:
                    await self.monitor_cog._check_profile(
                        "race_yt", platform="youtube"
                    )
        mock_send.assert_not_called()

        # 3. Unsubscribe during _send_alerts prevents orphaned seen entry
        self.db.add_subscription(
            "race_yt",
            111,
            222,
            "{url}",
            "",
            False,
            platform="youtube",
            event_type="live",
        )
        self.db.init_user_seen_posts(
            "race_yt", [], platform="youtube", event_type="live"
        )

        async def _unsub_on_send(*_args: object, **_kwargs: object) -> None:
            self.db.remove_subscription(
                "race_yt", 111, platform="youtube", event_type="live"
            )

        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={"live": [item2, item1], "scheduled": []},
        ):
            with mock.patch(
                "scraper.youtube.scrape_youtube_post_by_id",
                return_value=None,
            ):
                with mock.patch.object(
                    self.monitor_cog,
                    "_send_alerts",
                    side_effect=_unsub_on_send,
                ) as mock_send2:
                    await self.monitor_cog._check_profile(
                        "race_yt", platform="youtube"
                    )
        self.assertEqual(mock_send2.call_count, 1)
        self.assertFalse(
            self.db.has_seen_posts_entry(
                "race_yt", platform="youtube", event_type="live"
            )
        )

        # 4. Unsubscribe during mark_post_seen stops loop before second item
        self.db.add_subscription(
            "race_yt",
            111,
            222,
            "{url}",
            "",
            False,
            platform="youtube",
            event_type="live",
        )
        self.db.init_user_seen_posts(
            "race_yt", [], platform="youtube", event_type="live"
        )
        orig_mark = self.db.mark_post_seen

        def _unsub_after_mark(
            user: str,
            pid: str,
            platform: str = "threads",
            event_type: str | None = None,
        ) -> None:
            orig_mark(user, pid, platform=platform, event_type=event_type)
            self.db.remove_subscription(
                "race_yt", 111, platform="youtube", event_type="live"
            )

        with mock.patch(
            "scraper.scrape_youtube_streams",
            return_value={"live": [item2, item1], "scheduled": []},
        ):
            with mock.patch(
                "scraper.youtube.scrape_youtube_post_by_id",
                return_value=None,
            ):
                with mock.patch.object(
                    self.monitor_cog,
                    "_send_alerts",
                    new_callable=mock.AsyncMock,
                ) as mock_send3:
                    with mock.patch.object(
                        self.db,
                        "mark_post_seen",
                        side_effect=_unsub_after_mark,
                    ):
                        await self.monitor_cog._check_profile(
                            "race_yt", platform="youtube"
                        )
        self.assertEqual(mock_send3.call_count, 1)


if __name__ == "__main__":
    unittest.main()
