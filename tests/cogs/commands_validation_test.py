"""Validation, sanitization, and multi-platform tests for Commands cog."""

# pylint: disable=duplicate-code,protected-access

import os
import tempfile
import unittest
from unittest import mock

import discord
from discord.ext import commands

import config
import data
from cogs import commands as cog_commands


class CommandsValidationTest(unittest.IsolatedAsyncioTestCase):
    """Edge-case and security validation tests for Commands cog."""

    def setUp(self) -> None:
        """Sets up isolated DataStore and Commands cog."""
        self.test_dir = self.enterContext(
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "DATA_FILE",
                os.path.join(self.test_dir, "val_data.json"),
            )
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "SEEN_FILE",
                os.path.join(self.test_dir, "val_seen.json"),
            )
        )
        self.enterContext(
            mock.patch.object(
                data.DataStore,
                "DISPLAY_NAMES_FILE",
                os.path.join(self.test_dir, "val_names.json"),
            )
        )
        self.db = data.DataStore()
        self.mock_bot = mock.MagicMock(spec=commands.Bot)
        self.mock_bot.browser = mock.MagicMock()
        self.commands_cog = cog_commands.Commands(
            self.mock_bot, data_store=self.db
        )

    def _make_interaction(self, cmd_name: str = "cmd") -> mock.MagicMock:
        """Creates a mocked Discord interaction."""
        interaction = mock.MagicMock(spec=discord.Interaction)
        interaction.channel_id = 111
        interaction.guild_id = 222
        interaction.user.name = "adminuser"
        interaction.user.mention = "<@admin>"
        interaction.command.name = cmd_name
        interaction.response = mock.MagicMock()
        interaction.response.send_message = mock.AsyncMock()
        interaction.response.defer = mock.AsyncMock()
        interaction.followup = mock.MagicMock()
        interaction.followup.send = mock.AsyncMock()
        return interaction

    async def test_rejects_oversized_templates_and_invalid_targets(
        self,
    ) -> None:
        """Verifies oversized templates and invalid usernames/post IDs fail."""
        interaction = self._make_interaction("subscribe")
        await self.commands_cog.subscribe.callback(
            self.commands_cog,
            interaction=interaction,
            username="nasa",
            message="x" * 1501,
        )
        self.assertIn(
            "cannot exceed", interaction.response.send_message.call_args[0][0]
        )

        for bad_target in (
            "   ",
            "accounts/login",
            "https://evil.com/?next=instagram.com/nasa",
            "https://[bad",
            "[foo]/bar",
        ):
            interaction.response.send_message.reset_mock()
            await self.commands_cog.subscribe.callback(
                self.commands_cog,
                interaction=interaction,
                username=bad_target,
                message="hi",
                platform="instagram",
            )
            self.assertIn(
                "Invalid username",
                interaction.response.send_message.call_args[0][0],
            )

        interaction.response.send_message.reset_mock()
        await self.commands_cog.unsubscribe.callback(
            self.commands_cog, interaction, "   "
        )
        self.assertIn(
            "Invalid username",
            interaction.response.send_message.call_args[0][0],
        )

        interaction.response.send_message.reset_mock()
        await self.commands_cog.test_notify.callback(
            self.commands_cog, interaction, "   ", True
        )
        self.assertIn(
            "Invalid username",
            interaction.response.send_message.call_args[0][0],
        )

        interaction.response.send_message.reset_mock()
        await self.commands_cog.test_post.callback(
            self.commands_cog,
            interaction=interaction,
            post_id="../accounts/login",
            message="hi",
        )
        self.assertIn(
            "Invalid post ID",
            interaction.response.send_message.call_args[0][0],
        )

    async def test_multiplatform_autocomplete_isolation(self) -> None:
        """Verifies autocomplete URLs isolate Instagram from Threads."""
        interaction = self._make_interaction("test")
        self.db.add_subscription(
            "nasa", 111, 222, "t msg", "", False, platform="threads"
        )
        self.db.add_subscription(
            "nasa",
            111,
            222,
            "ig msg",
            "",
            False,
            include_media=True,
            platform="instagram",
        )
        choices = await self.commands_cog.autocomplete_username(
            interaction, "nasa"
        )
        ig_choice = [c for c in choices if "[Instagram]" in c.name][0]
        self.assertEqual(ig_choice.value, "https://www.instagram.com/nasa/")

        ig_post: data.PostDict = {
            "id": "ig_1",
            "code": "IGC1",
            "username": "nasa",
            "display_name": "NASA",
            "text": "hi",
            "timestamp": 1,
            "url": "https://www.instagram.com/p/IGC1/",
            "media_urls": ["https://a.jpg"],
        }
        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            with mock.patch(
                "scraper.scrape_user_posts", return_value=[ig_post]
            ) as mock_scrape:
                with mock.patch("scraper.scrape_post_by_id", return_value=None):
                    await self.commands_cog.test_notify.callback(
                        self.commands_cog, interaction, ig_choice.value, True
                    )
        mock_scrape.assert_called_once_with(
            self.mock_bot.browser, "nasa", platform="instagram"
        )

        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            await self.commands_cog.unsubscribe.callback(
                self.commands_cog, interaction, ig_choice.value
            )
        remaining = self.db.list_subscriptions(111)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["platform"], "threads")

    async def test_anonymous_post_chunks_and_sanitized_errors(self) -> None:
        """Verifies empty author handling, chunk truncation, and error cap."""
        interaction = self._make_interaction("post")
        anon_post: data.PostDict = {
            "id": "p_anon",
            "code": "ANON1",
            "username": "",
            "display_name": "",
            "text": "hi",
            "timestamp": 1,
            "url": "https://url",
            "media_urls": [],
        }
        with mock.patch.object(config, "ADMIN_CHANNEL_ID", 0):
            with mock.patch(
                "scraper.scrape_post_by_id", return_value=anon_post
            ):
                await self.commands_cog.test_post.callback(
                    self.commands_cog,
                    interaction=interaction,
                    post_id="ANON1",
                    message="{text} {url}",
                )

        self.assertEqual(cog_commands._chunk_message_lines([]), [])
        oversized = cog_commands._chunk_message_lines(["Z" * 2000], max_len=100)
        self.assertEqual(len(oversized), 1)
        self.assertEqual(len(oversized[0]), 100)

        interaction.followup.send.reset_mock()
        await cog_commands._send_error_feedback(
            interaction, "log", "U" * 2050, True
        )
        sent_err = interaction.followup.send.call_args[0][0]
        self.assertEqual(len(sent_err), 2000)
        self.assertNotIn("Traceback", sent_err)


if __name__ == "__main__":
    unittest.main()
