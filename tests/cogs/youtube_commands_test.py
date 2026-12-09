"""Unit tests for YouTube slash command integration."""

import os
import tempfile
import unittest
from unittest import mock

import discord

import config
import data
from cogs import commands


class TestYouTubeCommands(unittest.IsolatedAsyncioTestCase):
    """Tests for YouTube support in Commands cog."""

    async def asyncSetUp(self) -> None:
        """Sets up an isolated Commands cog and temporary DataStore."""
        self.test_dir = self.enterContext(
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "DATA_FILE",
                os.path.join(self.test_dir, "yt_cmd_data.json"),
            )
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "SEEN_FILE",
                os.path.join(self.test_dir, "yt_cmd_seen.json"),
            )
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "DISPLAY_NAMES_FILE",
                os.path.join(self.test_dir, "yt_cmd_display_names.json"),
            )
        )
        self.db = data.DataStore()
        self.db.subscriptions = []
        self.db.seen_posts = {}
        self.db.display_names = {}

        self.mock_bot = mock.MagicMock()
        self.mock_bot.browser = mock.MagicMock()
        self.commands_cog = commands.Commands(self.mock_bot, data_store=self.db)

    async def test_youtube_subscribe_list_autocomplete_test_and_post(
        self,
    ) -> None:
        """Verifies YouTube support across /subscribe, /list, /test, /post."""
        mock_interaction = mock.MagicMock(spec=discord.Interaction)
        mock_interaction.channel_id = 111
        mock_interaction.guild_id = 222
        mock_interaction.user.name = "adminuser"
        mock_interaction.user.mention = "<@admin>"
        mock_interaction.command.name = "subscribe"
        mock_interaction.response = mock.MagicMock()
        mock_interaction.response.send_message = mock.AsyncMock()
        mock_interaction.response.defer = mock.AsyncMock()
        mock_interaction.followup = mock.MagicMock()
        mock_interaction.followup.send = mock.AsyncMock()

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            await self.commands_cog.subscribe.callback(
                self.commands_cog,
                interaction=mock_interaction,
                username="https://www.youtube.com/@LofiGirl/streams",
                message="{name} 開台了！{url}",
                mention=None,
                overwrite=False,
                include_media=True,
                platform="threads",
            )
            sub_reply = mock_interaction.response.send_message.call_args[0][0]
            self.assertIn("on YouTube", sub_reply)
            self.assertIn("goes live.", sub_reply)

            # Duplicate notice includes YouTube label
            await self.commands_cog.subscribe.callback(
                self.commands_cog,
                interaction=mock_interaction,
                username="https://www.youtube.com/@LofiGirl",
                message="{name} 開台了！{url}",
                mention=None,
                overwrite=False,
                include_media=True,
                platform="threads",
            )
            dup_reply = mock_interaction.response.send_message.call_args[0][0]
            self.assertIn("on YouTube", dup_reply)

            # /list and autocomplete
            self.db.update_display_name(
                "lofigirl", "Lofi Girl", platform="youtube"
            )
            mock_interaction.command.name = "list"
            await self.commands_cog.list_subs.callback(
                self.commands_cog, mock_interaction
            )
            list_reply = mock_interaction.response.send_message.call_args[0][0]
            self.assertIn("[YouTube · Live]", list_reply)

            choices = await self.commands_cog.autocomplete_username(
                mock_interaction, "lofi"
            )
            self.assertEqual(len(choices), 1)
            self.assertEqual(
                choices[0].name, "[YouTube · Live] Lofi Girl (@lofigirl)"
            )
            self.assertEqual(
                choices[0].value, "https://www.youtube.com/@lofigirl"
            )

            # /test when channel has no live or ended streams
            mock_interaction.command.name = "test"
            empty_streams: dict[str, list[data.PostDict]] = {
                "live": [],
                "scheduled": [],
                "ended": [],
            }
            with mock.patch(
                "scraper.youtube.scrape_youtube_streams",
                return_value=empty_streams,
            ):
                await self.commands_cog.test_notify.callback(
                    self.commands_cog,
                    mock_interaction,
                    "https://www.youtube.com/@LofiGirl",
                    True,
                )
            self.assertIn(
                "No streams found for @lofigirl",
                mock_interaction.followup.send.call_args[0][0],
            )

            # /test when channel is live with thumbnail (include_media=True)
            mock_interaction.followup.send.reset_mock()
            live_post: data.PostDict = {
                "id": "ytCmdLive01",
                "code": "ytCmdLive01",
                "username": "lofigirl",
                "display_name": "Lofi Girl Radio",
                "text": "24/7 beats to study to",
                "timestamp": 0,
                "url": "https://youtu.be/ytCmdLive01",
                "media_urls": ["https://i.ytimg.com/vi/ytCmdLive01/hq720.jpg"],
            }
            enriched_live: data.PostDict = {
                **live_post,
                "timestamp": 1700000000,
                "media_urls": [
                    "https://i.ytimg.com/vi/ytCmdLive01/maxresdefault.jpg"
                ],
            }
            with mock.patch(
                "scraper.youtube.scrape_youtube_streams",
                return_value={
                    "live": [live_post],
                    "scheduled": [],
                    "ended": [],
                },
            ):
                with mock.patch(
                    "scraper.youtube.scrape_youtube_post_by_id",
                    return_value=enriched_live,
                ):
                    await self.commands_cog.test_notify.callback(
                        self.commands_cog,
                        mock_interaction,
                        "https://www.youtube.com/@LofiGirl",
                        False,
                    )
            live_view = mock_interaction.followup.send.call_args[1]["view"]
            _, live_gallery = live_view.children
            self.assertEqual(
                [item.media.url for item in live_gallery.items],
                ["https://i.ytimg.com/vi/ytCmdLive01/maxresdefault.jpg"],
            )

            # /post with youtu.be URL
            mock_interaction.followup.send.reset_mock()
            mock_interaction.command.name = "post"
            with mock.patch(
                "scraper.scrape_post_by_id", return_value=live_post
            ) as mock_post_scrape:
                await self.commands_cog.test_post.callback(
                    self.commands_cog,
                    interaction=mock_interaction,
                    post_id="https://youtu.be/ytCmdLive01",
                    message="{name}: {text} {url}",
                    mention=None,
                    include_media=True,
                    platform="threads",
                )
            mock_post_scrape.assert_called_once_with(
                self.mock_bot.browser, "ytCmdLive01", platform="youtube"
            )
            self.assertIn("view", mock_interaction.followup.send.call_args[1])

    async def test_hyphenated_youtube_handle_without_platform(self) -> None:
        """Verifies hyphenated handles work with /test and /unsubscribe."""
        mock_interaction = mock.MagicMock(spec=discord.Interaction)
        mock_interaction.channel_id = 111
        mock_interaction.guild_id = 222
        mock_interaction.user.name = "adminuser"
        mock_interaction.user.mention = "<@admin>"
        mock_interaction.command.name = "test"
        mock_interaction.response = mock.MagicMock()
        mock_interaction.response.send_message = mock.AsyncMock()
        mock_interaction.response.defer = mock.AsyncMock()
        mock_interaction.followup = mock.MagicMock()
        mock_interaction.followup.send = mock.AsyncMock()

        self.db.add_subscription(
            "my-yt-ch", 111, 222, "{url}", "", False, platform="youtube"
        )
        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            with mock.patch(
                "scraper.youtube.scrape_youtube_streams",
                return_value={"live": [], "scheduled": [], "ended": []},
            ):
                await self.commands_cog.test_notify.callback(
                    self.commands_cog, mock_interaction, "my-yt-ch", True
                )
            self.assertIn(
                "No streams found for @my-yt-ch",
                mock_interaction.followup.send.call_args[0][0],
            )

            mock_interaction.command.name = "unsubscribe"
            await self.commands_cog.unsubscribe.callback(
                self.commands_cog, mock_interaction, "my-yt-ch"
            )
            self.assertIn(
                "Unsubscribed from @my-yt-ch",
                mock_interaction.response.send_message.call_args[0][0],
            )

    async def test_youtube_scheduled_commands(self) -> None:
        """Verifies /subscribe, /list, /test, /unsubscribe for scheduled."""
        mock_interaction = mock.MagicMock(spec=discord.Interaction)
        mock_interaction.channel_id = 111
        mock_interaction.guild_id = 222
        mock_interaction.user.name = "adminuser"
        mock_interaction.user.mention = "<@admin>"
        mock_interaction.command.name = "subscribe"
        mock_interaction.response = mock.MagicMock()
        mock_interaction.response.send_message = mock.AsyncMock()
        mock_interaction.response.defer = mock.AsyncMock()
        mock_interaction.followup = mock.MagicMock()
        mock_interaction.followup.send = mock.AsyncMock()

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            # Subscribe to both live and scheduled on same channel
            await self.commands_cog.subscribe.callback(
                self.commands_cog,
                interaction=mock_interaction,
                username="https://www.youtube.com/@hololive",
                message="{name} 開台了！{url}",
                platform="youtube",
                event_type="live",
            )
            await self.commands_cog.subscribe.callback(
                self.commands_cog,
                interaction=mock_interaction,
                username="https://www.youtube.com/@hololive",
                message="{name} 預定 {time} 開台：{text} {url}",
                include_media=True,
                platform="youtube",
                event_type="scheduled",
            )
            sched_reply = mock_interaction.response.send_message.call_args[0][0]
            self.assertIn("schedules a stream.", sched_reply)

            # /list shows both badges
            mock_interaction.command.name = "list"
            await self.commands_cog.list_subs.callback(
                self.commands_cog, mock_interaction
            )
            list_msg = mock_interaction.response.send_message.call_args[0][0]
            self.assertIn("[YouTube · Live]", list_msg)
            self.assertIn("[YouTube · Scheduled]", list_msg)

            # Autocomplete deduplicates multi-event targets into one choice
            choices = await self.commands_cog.autocomplete_username(
                mock_interaction, "sched"
            )
            self.assertEqual(len(choices), 1)
            self.assertEqual(
                choices[0].name,
                "[YouTube · Live, Scheduled] hololive (@hololive)",
            )
            self.assertEqual(
                choices[0].value, "https://www.youtube.com/@hololive"
            )

            # /test scheduled when no upcoming verified streams
            mock_interaction.command.name = "test"
            cand: data.PostDict = {
                "id": "up_cand",
                "code": "up_cand",
                "username": "hololive",
                "display_name": "hololive",
                "text": "Countdown",
                "timestamp": 0,
                "url": "https://youtu.be/up_cand",
                "media_urls": ["https://img/cand.jpg"],
            }
            with mock.patch(
                "scraper.youtube.scrape_youtube_streams",
                return_value={"live": [], "scheduled": [cand], "ended": []},
            ):
                with mock.patch(
                    "scraper.youtube.scrape_youtube_upcoming_post_by_id",
                    return_value=None,
                ):
                    await self.commands_cog.test_notify.callback(
                        self.commands_cog,
                        mock_interaction,
                        "https://www.youtube.com/@hololive",
                        True,
                        event_type="scheduled",
                    )
            self.assertIn(
                "No streams found for @hololive",
                mock_interaction.followup.send.call_args[0][0],
            )

            # /test scheduled when verified upcoming stream exists
            mock_interaction.followup.send.reset_mock()
            verified: data.PostDict = {
                **cand,
                "timestamp": 1798698600,
                "media_urls": ["https://img/max.jpg"],
            }
            with mock.patch(
                "scraper.youtube.scrape_youtube_streams",
                return_value={"live": [], "scheduled": [cand]},
            ):
                with mock.patch(
                    "scraper.youtube.scrape_youtube_upcoming_post_by_id",
                    return_value=verified,
                ):
                    await self.commands_cog.test_notify.callback(
                        self.commands_cog,
                        mock_interaction,
                        "https://www.youtube.com/@hololive",
                        False,
                        event_type="scheduled",
                    )
            self.assertIn("view", mock_interaction.followup.send.call_args[1])

            # /unsubscribe only scheduled leaves live intact
            mock_interaction.command.name = "unsubscribe"
            await self.commands_cog.unsubscribe.callback(
                self.commands_cog,
                mock_interaction,
                "https://www.youtube.com/@hololive",
                event_type="scheduled",
            )
            remaining = self.db.list_subscriptions(111)
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0]["event_type"], "live")

    async def test_youtube_test_falls_back_to_latest_ended_stream(
        self,
    ) -> None:
        """Verifies /test falls back to latest ended VOD for live/scheduled."""
        mock_interaction = mock.MagicMock(spec=discord.Interaction)
        mock_interaction.channel_id = 111
        mock_interaction.guild_id = 222
        mock_interaction.user.name = "adminuser"
        mock_interaction.user.mention = "<@admin>"
        mock_interaction.command.name = "test"
        mock_interaction.response = mock.MagicMock()
        mock_interaction.response.defer = mock.AsyncMock()
        mock_interaction.followup = mock.MagicMock()
        mock_interaction.followup.send = mock.AsyncMock()

        self.db.add_subscription(
            "pumashen",
            111,
            222,
            "{name} 開台了！{text} {url}",
            "",
            False,
            include_media=False,
            platform="youtube",
            event_type="live",
        )
        self.db.add_subscription(
            "pumashen",
            111,
            222,
            "{name} 預定 {time} 開台：{text} {url}",
            "",
            False,
            include_media=True,
            platform="youtube",
            event_type="scheduled",
        )
        ended_vod: data.PostDict = {
            "id": "vod_latest",
            "code": "vod_latest",
            "username": "pumashen",
            "display_name": "Puma Shen",
            "text": "Last Night Live",
            "timestamp": 0,
            "url": "https://youtu.be/vod_latest",
            "media_urls": ["https://img/vod.jpg"],
        }
        enriched_vod: data.PostDict = {
            **ended_vod,
            "timestamp": 1796600000,
            "media_urls": ["https://img/vod_max.jpg"],
        }

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            # 1. Scheduled subscription falls back to enriched ended VOD,
            #    populating {time} and max-res MediaGallery thumb
            with mock.patch(
                "scraper.youtube.scrape_youtube_streams",
                return_value={
                    "live": [],
                    "scheduled": [],
                    "ended": [ended_vod],
                },
            ):
                with mock.patch(
                    "scraper.youtube.scrape_youtube_post_by_id",
                    return_value=enriched_vod,
                ):
                    await self.commands_cog.test_notify.callback(
                        self.commands_cog,
                        mock_interaction,
                        "https://www.youtube.com/@pumashen",
                        True,
                        event_type="scheduled",
                    )
            sent_view = mock_interaction.followup.send.call_args[1]["view"]
            text_item, gallery_item = sent_view.children
            self.assertIn("<t:1796600000:F>", text_item.content)
            self.assertIn("https://youtu.be/vod_latest", text_item.content)
            self.assertEqual(
                [item.media.url for item in gallery_item.items],
                ["https://img/vod_max.jpg"],
            )

            # 2. Live subscription falls back to raw ended VOD when
            #    watch-page enrichment returns None
            mock_interaction.followup.send.reset_mock()
            with mock.patch(
                "scraper.youtube.scrape_youtube_streams",
                return_value={
                    "live": [],
                    "scheduled": [],
                    "ended": [ended_vod],
                },
            ):
                with mock.patch(
                    "scraper.youtube.scrape_youtube_post_by_id",
                    return_value=None,
                ):
                    await self.commands_cog.test_notify.callback(
                        self.commands_cog,
                        mock_interaction,
                        "https://www.youtube.com/@pumashen",
                        True,
                        event_type="live",
                    )
            sent_live = mock_interaction.followup.send.call_args[0][0]
            self.assertIn("https://youtu.be/vod_latest", sent_live)
            self.assertIn("Last Night Live", sent_live)

    async def test_youtube_test_prefers_live_when_event_type_omitted(
        self,
    ) -> None:
        """Verifies /test prefers live over scheduled when event_type=None."""
        mock_interaction = mock.MagicMock(spec=discord.Interaction)
        mock_interaction.channel_id = 111
        mock_interaction.guild_id = 222
        mock_interaction.user.name = "adminuser"
        mock_interaction.user.mention = "<@admin>"
        mock_interaction.command.name = "test"
        mock_interaction.response = mock.MagicMock()
        mock_interaction.response.defer = mock.AsyncMock()
        mock_interaction.followup = mock.MagicMock()
        mock_interaction.followup.send = mock.AsyncMock()

        # Add scheduled FIRST, then live SECOND (mirroring real data.json order)
        self.db.add_subscription(
            "pumashen",
            111,
            222,
            "SCHED: {text} {url}",
            "",
            False,
            platform="youtube",
            event_type="scheduled",
        )
        self.db.add_subscription(
            "pumashen",
            111,
            222,
            "LIVE: {text} {url}",
            "",
            False,
            platform="youtube",
            event_type="live",
        )
        sample_stream: data.PostDict = {
            "id": "stream1",
            "code": "stream1",
            "username": "pumashen",
            "display_name": "Puma Shen",
            "text": "Live Show",
            "timestamp": 1796700000,
            "url": "https://youtu.be/stream1",
            "media_urls": [],
        }

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            with mock.patch(
                "scraper.scrape_youtube_test_stream",
                return_value=sample_stream,
            ) as mock_scrape:
                await self.commands_cog.test_notify.callback(
                    self.commands_cog,
                    mock_interaction,
                    "https://www.youtube.com/@pumashen",
                    True,
                    event_type=None,
                )
            mock_scrape.assert_awaited_once_with("pumashen", "live")
            self.assertIn(
                "LIVE: Live Show",
                mock_interaction.followup.send.call_args[0][0],
            )

            # When only scheduled exists, omitting event_type tests scheduled
            self.db.remove_subscription(
                "pumashen", 111, platform="youtube", event_type="live"
            )
            mock_interaction.followup.send.reset_mock()
            with mock.patch(
                "scraper.scrape_youtube_test_stream",
                return_value=sample_stream,
            ) as mock_scrape2:
                await self.commands_cog.test_notify.callback(
                    self.commands_cog,
                    mock_interaction,
                    "https://www.youtube.com/@pumashen",
                    True,
                    event_type=None,
                )
            mock_scrape2.assert_awaited_once_with("pumashen", "scheduled")
            self.assertIn(
                "SCHED: Live Show",
                mock_interaction.followup.send.call_args[0][0],
            )

    def test_slash_command_descriptions_within_discord_limit(self) -> None:
        """Verifies all command & option descriptions fit within 100 chars."""
        for cmd in self.commands_cog.get_app_commands():
            self.assertLessEqual(
                len(cmd.description),
                100,
                f"/{cmd.name} description exceeds 100 chars",
            )
            self.assertFalse(cmd.description.endswith("…"))
            for param in cmd.parameters:
                self.assertLessEqual(
                    len(param.description),
                    100,
                    f"/{cmd.name} {param.name} description exceeds 100 chars",
                )
                self.assertFalse(param.description.endswith("…"))


if __name__ == "__main__":
    unittest.main()
