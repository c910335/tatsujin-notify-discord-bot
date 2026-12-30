"""Unit tests for formatting and logging utility functions."""

# pylint: disable=protected-access

import unittest
from unittest import mock

import discord

import config
import data
import utils


def _make_sub(
    message: str,
    mention: str = "",
    include_media: bool = False,
    platform: str = "threads",
    username: str = "testuser",
) -> data.SubscriptionDict:
    """Creates a complete SubscriptionDict for test assertions."""
    return {
        "username": username,
        "channel_id": 123,
        "server_id": 456,
        "message": message,
        "mention": mention,
        "include_media": include_media,
        "platform": platform,
    }


class UtilsTest(unittest.IsolatedAsyncioTestCase):
    """Test cases for utils.py helper functions."""

    def test_format_notification_with_all_placeholders(self) -> None:
        """Verifies replacement of all supported variables in a template."""
        sub = _make_sub(
            "{mention} **{name}** posted: {text} - Link: {url}",
            mention="<@&789>",
        )
        post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "testuser",
            "display_name": "Test User",
            "text": "Hello World!",
            "timestamp": 1600000000,
            "url": "https://www.threads.com/@testuser/post/C123",
            "media_urls": [],
        }

        result = utils.format_notification(sub, post, "Test User")
        expected = (
            "<@&789> **Test User** posted: Hello World! - "
            "Link: https://www.threads.com/@testuser/post/C123"
        )
        self.assertEqual(result, expected)

    def test_format_notification_blocks_template_and_mention_injection(
        self,
    ) -> None:
        """Verifies single-pass replacement and Discord mention escaping."""
        sub = _make_sub(
            "{mention} **{name}**: {text} ({url})", mention="<@&789>"
        )
        post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "testuser",
            "display_name": "{mention} @everyone",
            "text": "Hello {mention} {url} @everyone @here",
            "timestamp": 1600000000,
            "url": "https://www.threads.com/@testuser/post/C123",
            "media_urls": [],
        }
        result = utils.format_notification(sub, post, "{mention} @everyone")
        self.assertTrue(result.startswith("<@&789> "))
        # Untrusted {mention} and {url} tokens remain literal
        self.assertIn("{mention} {url}", result)
        self.assertEqual(result.count("<@&789>"), 1)
        # Raw @everyone / @here are escaped
        self.assertNotIn("@everyone", result)
        self.assertNotIn("@here", result)

    def test_build_allowed_mentions(self) -> None:
        """Verifies build_allowed_mentions scopes pings strictly."""
        none_am = utils.build_allowed_mentions("")
        self.assertFalse(none_am.everyone)
        self.assertFalse(none_am.roles)
        self.assertFalse(none_am.users)

        role_am = utils.build_allowed_mentions("<@&789>")
        self.assertFalse(role_am.everyone)
        self.assertFalse(role_am.users)
        self.assertEqual(len(role_am.roles), 1)
        self.assertEqual(role_am.roles[0].id, 789)

        user_am = utils.build_allowed_mentions("<@!12345>")
        self.assertFalse(user_am.everyone)
        self.assertFalse(user_am.roles)
        self.assertEqual(len(user_am.users), 1)
        self.assertEqual(user_am.users[0].id, 12345)

    def test_format_notification_prepends_url_if_not_in_message(self) -> None:
        """Verifies that URL is prepended if {url} is missing."""
        sub = _make_sub("{name} 有新貼文！")
        post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "testuser",
            "display_name": "Test User",
            "text": "Hello!",
            "timestamp": 1600000000,
            "url": "https://www.threads.com/@testuser/post/C123",
            "media_urls": [],
        }

        result = utils.format_notification(sub, post, "Test User")
        expected = (
            "https://www.threads.com/@testuser/post/C123\nTest User 有新貼文！"
        )
        self.assertEqual(result, expected)

    def test_format_notification_prepends_mention_if_not_in_message(
        self,
    ) -> None:
        """Verifies that mention is prepended if {mention} is missing."""
        sub = _make_sub("{name} 發文囉！ {url}", mention="<@&789>")
        post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "testuser",
            "display_name": "Test User",
            "text": "Hello!",
            "timestamp": 1600000000,
            "url": "https://www.threads.com/@testuser/post/C123",
            "media_urls": [],
        }

        result = utils.format_notification(sub, post, "Test User")
        expected = (
            "<@&789> Test User 發文囉！ "
            "https://www.threads.com/@testuser/post/C123"
        )
        self.assertEqual(result, expected)

    def test_get_preview_text_logic(self) -> None:
        """Verifies get_preview_text helper logic for characters and lines."""
        self.assertEqual(utils.get_preview_text(""), "")
        self.assertEqual(utils.get_preview_text("line1\nline2"), "line1\nline2")
        self.assertEqual(
            utils.get_preview_text("line1\nline2\nline3\nline4"),
            "line1\nline2\nline3\n...",
        )
        self.assertEqual(utils.get_preview_text("a" * 110), "a" * 100 + "...")
        text4 = "a" * 40 + "\n" + "b" * 40 + "\n" + "c" * 40 + "\nline4"
        expected = ("a" * 40 + "\n" + "b" * 40 + "\n" + "c" * 40)[:100] + "..."
        self.assertEqual(utils.get_preview_text(text4), expected)
        self.assertEqual(
            utils.get_preview_text("a" * 100 + "\nextra"), "a" * 100 + "\n..."
        )

    def test_format_notification_with_preview_text(self) -> None:
        """Verifies replacement of {preview_text} in message template."""
        sub = _make_sub("Preview:\n{preview_text}\n{url}")
        post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "testuser",
            "display_name": "Test User",
            "text": "line1\nline2\nline3\nline4",
            "timestamp": 1600000000,
            "url": "https://www.threads.com/@testuser/post/C123",
            "media_urls": [],
        }
        result = utils.format_notification(sub, post, "Test User")
        expected = (
            "Preview:\nline1\nline2\nline3\n...\n"
            "https://www.threads.com/@testuser/post/C123"
        )
        self.assertEqual(result, expected)

    def test_quote_text_logic(self) -> None:
        """Verifies _quote_text helper wraps lines with '> '."""
        self.assertEqual(utils._quote_text(""), "")
        self.assertEqual(utils._quote_text("   \n  "), "")
        self.assertEqual(utils._quote_text("hello"), "\n> hello\n")
        self.assertEqual(
            utils._quote_text("line1\nline2\nline3"),
            "\n> line1\n> line2\n> line3\n",
        )

    def test_format_notification_with_quoted_text(self) -> None:
        """Verifies {quoted_text} and {quoted_preview_text} replacements."""
        base_post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "testuser",
            "display_name": "Test User",
            "text": "line1\nline2",
            "timestamp": 1600000000,
            "url": "https://url",
            "media_urls": [],
        }

        sub = _make_sub("**{name}**:{quoted_text}{url}")
        result = utils.format_notification(sub, base_post, "T")
        self.assertEqual(result, "**T**:\n> line1\n> line2\nhttps://url")

        empty_post: data.PostDict = {**base_post, "text": ""}
        result = utils.format_notification(sub, empty_post, "T")
        self.assertEqual(result, "**T**:https://url")

        sub["message"] = "**{name}**:{quoted_preview_text}{url}"
        long_post: data.PostDict = {
            **base_post,
            "text": "line1\nline2\nline3\nline4",
        }
        result = utils.format_notification(sub, long_post, "T")
        self.assertEqual(
            result,
            "**T**:\n> line1\n> line2\n> line3\n> ...\nhttps://url",
        )

        result = utils.format_notification(sub, empty_post, "T")
        self.assertEqual(result, "**T**:https://url")

    def test_format_notification_with_include_media(self) -> None:
        """Verifies inclusion and exclusion of media URLs."""
        sub = _make_sub("{name} 發文囉！", include_media=True)
        post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "testuser",
            "display_name": "Test User",
            "text": "Hello!",
            "timestamp": 1600000000,
            "url": "https://www.threads.com/@testuser/post/C123",
            "media_urls": ["https://img1.jpg", "https://img2.jpg"],
        }
        result = utils.format_notification(sub, post, "Test User")
        expected = (
            "https://www.threads.com/@testuser/post/C123\nTest User 發文囉！"
        )
        self.assertEqual(result, expected)

        view = utils.get_media_gallery_view(sub, post, "payload text")
        self.assertIsNotNone(view)
        self.assertEqual(len(view.children), 2)
        self.assertEqual(view.children[0].content, "payload text")
        self.assertEqual(len(view.children[1].items), 2)

        sub["include_media"] = False
        self.assertIsNone(
            utils.get_media_gallery_view(sub, post, "payload text")
        )

        sub["include_media"] = True
        post["media_urls"] = []
        self.assertIsNone(
            utils.get_media_gallery_view(sub, post, "payload text")
        )

        sub["include_media"] = True
        post["media_urls"] = [f"https://img{i}.jpg" for i in range(12)]
        result_many = utils.format_notification(sub, post, "Test User")
        self.assertIn("2 additional media items were omitted", result_many)

        view_many = utils.get_media_gallery_view(sub, post, result_many)
        self.assertIsNotNone(view_many)
        self.assertEqual(len(view_many.children[1].items), 10)

    def test_format_notification_truncates_over_2000_chars(self) -> None:
        """Verifies notification payload is capped at 2000 characters."""
        sub = _make_sub("Long caption: {text}")
        post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "testuser",
            "display_name": "Test User",
            "text": "A" * 2500,
            "timestamp": 1600000000,
            "url": "https://www.threads.com/@testuser/post/C123",
            "media_urls": [],
        }
        result = utils.format_notification(sub, post, "Test User")
        self.assertEqual(len(result), 2000)
        self.assertTrue(result.endswith("..."))

    async def test_log_interaction_sends_to_admin(self) -> None:
        """Verifies logging command sends sanitized logs to admin channel."""
        mock_interaction = mock.MagicMock()
        mock_interaction.user.name = "testuser"
        mock_interaction.user.mention = "<@123>"
        mock_interaction.channel_id = 456
        mock_interaction.guild_id = 789
        mock_interaction.command.name = "subscribe"

        mock_client = mock.MagicMock()
        mock_channel = mock.MagicMock()
        mock_channel.send = mock.AsyncMock()
        mock_client.get_channel.return_value = None
        mock_client.fetch_channel = mock.AsyncMock(return_value=mock_channel)
        mock_interaction.client = mock_client

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 999):
            await utils.log_interaction(
                mock_interaction, username="targetuser", msg="`" + "x" * 2200
            )

        mock_client.get_channel.assert_called_once_with(999)
        mock_client.fetch_channel.assert_called_once_with(999)
        mock_channel.send.assert_called_once()
        sent = mock_channel.send.call_args[0][0]
        self.assertEqual(len(sent), 2000)
        self.assertIn("targetuser", sent)
        self.assertEqual(
            mock_channel.send.call_args[1]["allowed_mentions"].to_dict(),
            discord.AllowedMentions.none().to_dict(),
        )

        # Cached admin channel hit skips fetch_channel
        mock_client.get_channel.return_value = mock_channel
        mock_client.fetch_channel.reset_mock()
        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 999):
            await utils.log_interaction(mock_interaction, username="cached")
        mock_client.fetch_channel.assert_not_called()

    async def test_log_interaction_handles_exception_gracefully(self) -> None:
        """Verifies that error in sending to admin is handled gracefully."""
        mock_interaction = mock.MagicMock()
        mock_interaction.user.name = "testuser"
        mock_interaction.user.mention = "<@123>"
        mock_interaction.channel_id = 456
        mock_interaction.guild_id = 789
        mock_interaction.command.name = "subscribe"

        mock_client = mock.MagicMock()
        mock_client.get_channel.side_effect = discord.DiscordException(
            "Discord Error"
        )
        mock_interaction.client = mock_client

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 999):
            await utils.log_interaction(mock_interaction, username="targetuser")

    def test_parse_target_input(self) -> None:
        """Verifies URL/identifier parsing and host validation rules."""
        self.assertEqual(utils.parse_target_input(""), ("threads", ""))
        self.assertEqual(
            utils.parse_target_input("", default_platform=None), (None, "")
        )

        # Instagram profile, post, reel, and invalid/reserved URLs
        self.assertEqual(
            utils.parse_target_input("https://www.instagram.com/nasa/"),
            ("instagram", "nasa"),
        )
        self.assertEqual(
            utils.parse_target_input("https://instagram.com/pumashen"),
            ("instagram", "pumashen"),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/p/DdEo7DPG8x2/"
            ),
            ("instagram", "DdEo7DPG8x2"),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/reel/DcMXl1IPNtB/"
            ),
            ("instagram", "DcMXl1IPNtB"),
        )
        self.assertEqual(
            utils.parse_target_input("https://www.instagram.com/"),
            ("instagram", ""),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/accounts/login/"
            ),
            ("instagram", ""),
        )

        # Threads profile, post, shortlink, and bare root URLs
        self.assertEqual(
            utils.parse_target_input("https://www.threads.net/@c910335"),
            ("threads", "c910335"),
        )
        self.assertEqual(
            utils.parse_target_input("https://www.threads.com/@c910335/"),
            ("threads", "c910335"),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.threads.com/@c910335/post/DH_eOgcSUww"
            ),
            ("threads", "DH_eOgcSUww"),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.threads.com/post/DH_eOgcSUww"
            ),
            ("threads", "DH_eOgcSUww"),
        )
        self.assertEqual(
            utils.parse_target_input("https://www.threads.net/t/DH_eOgcSUww"),
            ("threads", "DH_eOgcSUww"),
        )
        self.assertEqual(
            utils.parse_target_input("https://www.threads.com/"),
            ("threads", ""),
        )
        self.assertEqual(
            utils.parse_target_input("https://www.threads.com/about"),
            ("threads", ""),
        )

        # Spoofed or malformed IPv6 bracket URLs must be rejected safely
        self.assertEqual(
            utils.parse_target_input(
                "https://evil.com/?next=instagram.com/nasa"
            ),
            ("threads", ""),
        )
        self.assertEqual(
            utils.parse_target_input("https://fakeinstagram.com/nasa"),
            ("threads", ""),
        )
        self.assertEqual(
            utils.parse_target_input("https://evil.com/threads.net/@alice"),
            ("threads", ""),
        )
        self.assertEqual(
            utils.parse_target_input("https://[bad"),
            ("threads", ""),
        )
        self.assertEqual(
            utils.parse_target_input("[foo]/bar"),
            ("threads", ""),
        )

        # Scheme-less URLs
        self.assertEqual(
            utils.parse_target_input("instagram.com/nasa"),
            ("instagram", "nasa"),
        )
        self.assertEqual(
            utils.parse_target_input("threads.net/@c910335"),
            ("threads", "c910335"),
        )

        # Bare handles, whitespace-before-@, and usernames containing "threads."
        self.assertEqual(
            utils.parse_target_input("@nasa", default_platform="instagram"),
            ("instagram", "nasa"),
        )
        self.assertEqual(
            utils.parse_target_input(" @c910335", default_platform=None),
            (None, "c910335"),
        )
        self.assertEqual(
            utils.parse_target_input("threads.fan", default_platform=None),
            (None, "threads.fan"),
        )
        self.assertEqual(
            utils.parse_target_input("unknown/path"),
            ("threads", "unknown/path"),
        )

    def test_validation_helpers(self) -> None:
        """Verifies username and post ID validation allowlists."""
        self.assertTrue(utils.is_valid_username("nasa", "instagram"))
        self.assertTrue(utils.is_valid_username("threads.fan"))
        self.assertFalse(utils.is_valid_username(""))
        self.assertFalse(utils.is_valid_username("accounts/login", "instagram"))
        self.assertFalse(utils.is_valid_username("accounts", "instagram"))
        self.assertTrue(utils.is_valid_post_id("DH_eOgcSUww"))
        self.assertFalse(utils.is_valid_post_id(""))
        self.assertFalse(utils.is_valid_post_id("../accounts/login"))

    def test_format_notification_instagram_fallback_url(self) -> None:
        """Verifies Instagram URL fallback when {url} is omitted."""
        sub = _make_sub(
            "{name} 有新動態！", platform="instagram", username="nasa"
        )
        post: data.PostDict = {
            "id": "post123",
            "code": "DdEo7DPG8x2",
            "username": "nasa",
            "display_name": "NASA",
            "text": "Space news!",
            "timestamp": 1600000000,
            "url": None,
            "media_urls": [],
        }

        result = utils.format_notification(sub, post, "NASA")
        expected = "https://www.instagram.com/p/DdEo7DPG8x2/\nNASA 有新動態！"
        self.assertEqual(result, expected)

    def test_format_notification_threads_fallback_url(self) -> None:
        """Verifies Threads URL fallback when post url is missing."""
        sub = _make_sub("{name}: {url}", username="c910335")
        post: data.PostDict = {
            "id": "post123",
            "code": "C123",
            "username": "c910335",
            "display_name": "達人",
            "text": "Hello",
            "timestamp": 1600000000,
            "url": None,
            "media_urls": [],
        }

        result = utils.format_notification(sub, post, "達人")
        expected = "達人: https://www.threads.com/@c910335/post/C123"
        self.assertEqual(result, expected)

        # Fallback when username is also empty uses /post/{code}
        anon_post: data.PostDict = {**post, "username": "", "display_name": ""}
        anon_result = utils.format_notification(sub, anon_post, "")
        self.assertEqual(anon_result, ": https://www.threads.com/post/C123")

    def test_format_duration(self) -> None:
        """Verifies duration formatting for various seconds values."""
        self.assertEqual(utils.format_duration(0), "0s")
        self.assertEqual(utils.format_duration(45), "45s")
        self.assertEqual(utils.format_duration(60), "1m")
        self.assertEqual(utils.format_duration(90), "1m 30s")
        self.assertEqual(utils.format_duration(1800), "30m")
        self.assertEqual(utils.format_duration(3600), "1h")
        self.assertEqual(utils.format_duration(3665), "1h 1m 5s")
        self.assertEqual(utils.format_duration(7200), "2h")
        self.assertEqual(utils.format_duration(43200), "12h")
        self.assertEqual(utils.format_duration(-5), "0s")

    def test_youtube_url_parsing_validation_and_formatting(self) -> None:
        """Verifies YouTube URLs, handle validation, platform name, and URLs."""
        self.assertEqual(utils.format_platform_name("youtube"), "YouTube")
        self.assertEqual(utils.format_platform_name("instagram"), "Instagram")
        self.assertEqual(utils.format_platform_name("threads"), "Threads")
        self.assertEqual(utils.format_platform_name("custom"), "Custom")
        self.assertEqual(utils.format_event_type_name("live"), "Live")
        self.assertEqual(utils.format_event_type_name("scheduled"), "Scheduled")
        self.assertEqual(utils.format_event_type_name("other"), "Other")
        self.assertEqual(utils.format_event_type_name(""), "")
        self.assertEqual(utils.format_event_type_name(None), "")

        # YouTube channel URLs & handles (including hyphens)
        self.assertEqual(
            utils.parse_target_input("https://www.youtube.com/@LofiGirl"),
            ("youtube", "LofiGirl"),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.youtube.com/@my-channel/streams"
            ),
            ("youtube", "my-channel"),
        )
        self.assertEqual(
            utils.parse_target_input("youtube.com/@LofiGirl/live"),
            ("youtube", "LofiGirl"),
        )
        self.assertEqual(
            utils.parse_target_input("https://www.youtube.com/"),
            ("youtube", ""),
        )
        self.assertEqual(
            utils.parse_target_input("https://www.youtube.com/feed/trending"),
            ("youtube", ""),
        )

        # YouTube video / stream / shorts / youtu.be URLs
        self.assertEqual(
            utils.parse_target_input(
                "https://www.youtube.com/watch?v=4t4AQ15yj1M&t=10"
            ),
            ("youtube", "4t4AQ15yj1M"),
        )
        self.assertEqual(
            utils.parse_target_input("https://www.youtube.com/watch"),
            ("youtube", ""),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.youtube.com/live/4t4AQ15yj1M"
            ),
            ("youtube", "4t4AQ15yj1M"),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://m.youtube.com/shorts/KUFkneOCFos"
            ),
            ("youtube", "KUFkneOCFos"),
        )
        self.assertEqual(
            utils.parse_target_input("https://youtu.be/4t4AQ15yj1M?si=xyz"),
            ("youtube", "4t4AQ15yj1M"),
        )
        self.assertEqual(
            utils.parse_target_input("https://youtu.be/"),
            ("youtube", ""),
        )

        # Validation allows hyphens on YouTube/platform-agnostic, not Threads/IG
        self.assertTrue(utils.is_valid_username("my-yt_ch.1", "youtube"))
        self.assertTrue(utils.is_valid_username("my-yt_ch.1", None))
        self.assertFalse(utils.is_valid_username("bad/handle", "youtube"))
        self.assertFalse(utils.is_valid_username("my-handle", "threads"))
        self.assertFalse(utils.is_valid_username("my-handle", "instagram"))

        # Notification fallback uses youtu.be and supports include_media
        sub = _make_sub(
            "{name} 開台了！{text} {url}",
            platform="youtube",
            username="lofigirl",
            include_media=True,
        )
        yt_post: data.PostDict = {
            "id": "4t4AQ15yj1M",
            "code": "4t4AQ15yj1M",
            "username": "lofigirl",
            "display_name": "Lofi Girl",
            "text": "christmas lofi radio",
            "timestamp": 0,
            "url": None,
            "media_urls": ["https://i.ytimg.com/vi/4t4AQ15yj1M/hq720.jpg"],
        }
        msg = utils.format_notification(sub, yt_post, "Lofi Girl")
        self.assertEqual(
            msg,
            "Lofi Girl 開台了！christmas lofi radio https://youtu.be/4t4AQ15yj1M",
        )
        view = utils.get_media_gallery_view(sub, yt_post, msg)
        self.assertIsNotNone(view)

        # {time} formats Unix epoch as Discord dynamic timestamp (<t:ts:F>)
        sched_sub = _make_sub(
            "{name} 預定 {time} 開台！{url}",
            platform="youtube",
            username="hololive",
        )
        sched_post: data.PostDict = {**yt_post, "timestamp": 1798698600}
        self.assertEqual(
            utils.format_notification(sched_sub, sched_post, "hololive"),
            "hololive 預定 <t:1798698600:F> 開台！https://youtu.be/4t4AQ15yj1M",
        )
        # Timestamp 0 yields empty {time}
        self.assertEqual(
            utils.format_notification(sched_sub, yt_post, "hololive"),
            "hololive 預定  開台！https://youtu.be/4t4AQ15yj1M",
        )

    def test_traversal_usernames_uppercase_schemes_and_target_kind(
        self,
    ) -> None:
        """Verifies dot-only rejection, scheme casing, and URL kind filter."""
        for bad_user in (".", "..", "..."):
            for plat in (None, "threads", "instagram", "youtube"):
                self.assertFalse(utils.is_valid_username(bad_user, plat))

        self.assertEqual(
            utils.parse_target_input("HTTPS://www.instagram.com/nasa/"),
            ("instagram", "nasa"),
        )
        self.assertEqual(
            utils.parse_target_input("Https://youtu.be/4t4AQ15yj1M"),
            ("youtube", "4t4AQ15yj1M"),
        )

        # Profile-only mode rejects post/video URLs
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/p/DdEo7DPG8x2/",
                target_kind="profile",
            ),
            ("instagram", ""),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://youtu.be/4t4AQ15yj1M", target_kind="profile"
            ),
            ("youtube", ""),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.threads.com/@c910335/post/DH_eOgcSUww",
                target_kind="profile",
            ),
            ("threads", ""),
        )

        # Post-only mode rejects profile URLs and accepts post/video URLs
        self.assertEqual(
            utils.parse_target_input(
                "https://www.youtube.com/@LofiGirl", target_kind="post"
            ),
            ("youtube", ""),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.threads.com/@c910335", target_kind="post"
            ),
            ("threads", ""),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/p/DdEo7DPG8x2/", target_kind="post"
            ),
            ("instagram", "DdEo7DPG8x2"),
        )
        # User-prefixed Instagram post/reel URLs vs profile /reels/ tab
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/nasa/p/DdEo7DPG8x2/",
                target_kind="post",
            ),
            ("instagram", "DdEo7DPG8x2"),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/nasa/reel/DcMXl1IPNtB/",
                target_kind="post",
            ),
            ("instagram", "DcMXl1IPNtB"),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/nasa/p/DdEo7DPG8x2/",
                target_kind="profile",
            ),
            ("instagram", ""),
        )
        self.assertEqual(
            utils.parse_target_input(
                "https://www.instagram.com/nasa/reels/", target_kind="profile"
            ),
            ("instagram", "nasa"),
        )


if __name__ == "__main__":
    unittest.main()
