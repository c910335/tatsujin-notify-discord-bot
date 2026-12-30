"""Slash commands cog for managing subscriptions."""

import traceback

import discord
from discord import app_commands
from discord.ext import commands

import browser
import config
import data
import scraper
import utils

MAX_MESSAGE_TEMPLATE_LEN = 1500
PLATFORM_CHOICES = [
    app_commands.Choice(name="Threads", value=data.Platform.THREADS),
    app_commands.Choice(name="Instagram", value=data.Platform.INSTAGRAM),
    app_commands.Choice(name="YouTube", value=data.Platform.YOUTUBE),
]
EVENT_TYPE_CHOICES = [
    app_commands.Choice(name="Live", value=data.EventType.LIVE),
    app_commands.Choice(name="Scheduled", value=data.EventType.SCHEDULED),
]


def _validate_message_template(message: str) -> str | None:
    """Validates a user-supplied notification message template.

    Args:
        message: The notification message template string.

    Returns:
        An error message string if invalid, or None if valid.
    """
    if "`" in message:
        return "Error: Message template cannot contain backticks (`)."
    if len(message) > MAX_MESSAGE_TEMPLATE_LEN:
        return (
            "Error: Message template cannot exceed "
            f"{MAX_MESSAGE_TEMPLATE_LEN} characters."
        )
    return None


def _format_subscription_notice(
    sub: data.SubscriptionDict,
    display_name: str,
) -> str:
    """Formats confirmation notice for newly added subscription.

    Args:
        sub: The subscription configuration dictionary.
        display_name: Formatted display name.

    Returns:
        The message string to reply with.
    """
    platform_desc = (
        f" on {utils.format_platform_name(sub['platform'])}"
        if sub["platform"] != data.Platform.THREADS
        else ""
    )
    if sub["platform"] == data.Platform.YOUTUBE:
        action_desc = (
            "schedules a stream"
            if sub.get("event_type") == data.EventType.SCHEDULED
            else "goes live"
        )
    else:
        action_desc = "posts"
    mention_desc = f" and will ping {sub['mention']}" if sub["mention"] else ""
    notice = (
        f"I will send notifications to <#{sub['channel_id']}> with the message"
        f" (`{sub['message']}`){mention_desc} when **{display_name}** "
        f"(@{sub['username']}{platform_desc}) {action_desc}."
    )
    return notice[:1997] + "..." if len(notice) > 2000 else notice


def _format_duplicate_notice(
    username: str,
    platform: str,
    event_type: str = "",
) -> str:
    """Formats notice when subscription already exists in channel.

    Args:
        username: Cleaned social media username.
        platform: Social platform string.
        event_type: Optional normalized event type for YouTube.

    Returns:
        The message string to reply with.
    """
    ev_label = utils.format_event_type_name(event_type)
    ev_suffix = f" ({ev_label})" if ev_label else ""
    platform_desc = (
        f" on {utils.format_platform_name(platform)}{ev_suffix}"
        if platform != data.Platform.THREADS
        else ""
    )
    return (
        f"Already subscribed to @{username}{platform_desc} in this "
        "channel. Pass `overwrite: True` to update the configuration."
    )


def _format_sub_item(
    db: data.DataStore, idx: int, sub: data.SubscriptionDict
) -> str:
    """Formats an individual subscription item for /list.

    Args:
        db: The DataStore instance.
        idx: 0-based index of the subscription.
        sub: The subscription dictionary.

    Returns:
        Formatted string describing the subscription.
    """
    sub_platform = sub.get("platform", data.Platform.THREADS)
    display_name = db.get_display_name(sub["username"], platform=sub_platform)
    mention_desc = f" — pings {sub['mention']}" if sub["mention"] else ""
    media_desc = " (no media)" if not sub.get("include_media", False) else ""
    plat_label = utils.format_platform_name(sub_platform)
    ev_label = utils.format_event_type_name(sub.get("event_type"))
    badge_text = f"{plat_label} · {ev_label}" if ev_label else plat_label
    platform_badge = f"[{badge_text}] "
    label = (
        f"{idx + 1}. **{platform_badge}{display_name}** "
        f"(@{sub['username']}){mention_desc}{media_desc}:"
    )
    return f"{label}\n```\n{sub['message']}\n```"


def _chunk_message_lines(lines: list[str], max_len: int = 1900) -> list[str]:
    """Chunks formatted lines to stay within Discord 2000-char message limits.

    Truncates any individual line that exceeds max_len so no chunk overflows.

    Args:
        lines: List of message lines.
        max_len: Maximum character length per chunk.

    Returns:
        List of chunked message strings.
    """
    chunks: list[str] = []
    current_chunk: list[str] = []
    current_len = 0
    for raw_line in lines:
        line = (
            raw_line[: max_len - 3] + "..."
            if len(raw_line) > max_len
            else raw_line
        )
        line_len = len(line) + 1
        if current_len + line_len > max_len and current_chunk:
            chunks.append("\n".join(current_chunk))
            current_chunk = [line]
            current_len = len(line)
        else:
            current_chunk.append(line)
            current_len += line_len
    if current_chunk:
        chunks.append("\n".join(current_chunk))
    return chunks


def _find_channel_sub(
    db: data.DataStore,
    username: str,
    channel_id: int | None,
    platform: str | None,
    event_type: str | None = None,
) -> data.SubscriptionDict | None:
    """Finds a matching subscription for a user in a specific channel.

    When event_type is omitted and a YouTube target has both scheduled and
    live subscriptions, prefers the live subscription.

    Args:
        db: The DataStore instance.
        username: The cleaned username.
        channel_id: The Discord channel ID.
        platform: Optional platform filter.
        event_type: Optional event type filter for YouTube.

    Returns:
        SubscriptionDict if found, None otherwise.
    """
    subs = db.get_subscriptions_for_user(
        username, platform=platform, event_type=event_type
    )
    channel_subs = [s for s in subs if s["channel_id"] == channel_id]
    if not channel_subs:
        return None
    first = channel_subs[0]
    if event_type is None and first.get("platform") == data.Platform.YOUTUBE:
        for sub in channel_subs:
            if sub.get("event_type") == data.EventType.LIVE:
                return sub
    return first


async def _fetch_test_user_post(
    browser_inst: browser.Browser,
    username: str,
    target_sub: data.SubscriptionDict,
) -> data.PostDict | None:
    """Fetches the latest post or YouTube stream for a test notification.

    Args:
        browser_inst: Active Playwright browser instance.
        username: Cleaned username.
        target_sub: Subscription dictionary for configuration.

    Returns:
        PostDict if found, None otherwise.

    Raises:
        scraper.RateLimitError: If Threads or Instagram rate-limits the fetch.
        scraper.YouTubeScrapeError: If YouTube scraping fails.
        playwright.async_api.Error: If browser launch, context, or page
            creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    actual_platform = target_sub.get("platform", data.Platform.THREADS)
    if actual_platform == data.Platform.YOUTUBE:
        event_type = target_sub.get("event_type", data.EventType.LIVE.value)
        return await scraper.scrape_youtube_test_stream(username, event_type)

    posts = await scraper.scrape_user_posts(
        browser_inst, username, platform=actual_platform
    )
    if not posts:
        return None

    latest_post = posts[0]
    if (
        actual_platform == data.Platform.INSTAGRAM
        and target_sub.get("include_media", False)
        and len(latest_post.get("media_urls", [])) <= 1
    ):
        detailed = await scraper.scrape_post_by_id(
            browser_inst, latest_post["code"], platform=data.Platform.INSTAGRAM
        )
        if detailed and detailed.get("media_urls"):
            latest_post["media_urls"] = detailed["media_urls"]
    return latest_post


async def _send_post_notification(
    interaction: discord.Interaction,
    sub: data.SubscriptionDict,
    post: data.PostDict,
    display_name: str,
    silent: bool,
) -> None:
    """Dispatches a formatted notification message or gallery view.

    Args:
        interaction: Discord interaction to reply to.
        sub: Subscription configuration.
        post: Scraped post data.
        display_name: Resolved user display name.
        silent: Whether response should be ephemeral.
    """
    payload = utils.format_notification(sub, post, display_name)
    view = utils.get_media_gallery_view(sub, post, payload)
    allowed_mentions = utils.build_allowed_mentions(sub.get("mention", ""))

    print(
        f"Trigger a test notification for {display_name} "
        f"(@{sub['username']}) to "
        f"{interaction.channel_id}:{interaction.guild_id}"
    )
    if view is not None:
        await interaction.followup.send(
            view=view, ephemeral=silent, allowed_mentions=allowed_mentions
        )
    else:
        await interaction.followup.send(
            payload, ephemeral=silent, allowed_mentions=allowed_mentions
        )


async def _send_error_feedback(
    interaction: discord.Interaction,
    log_msg: str,
    user_msg: str,
    silent: bool,
) -> None:
    """Logs full traceback to server output and sends sanitized user feedback.

    Args:
        interaction: Discord interaction to reply to.
        log_msg: Message to print to server logs.
        user_msg: Header message to show to the user.
        silent: Whether response should be ephemeral.
    """
    error_trace = traceback.format_exc()
    print(f"{log_msg}:\n{error_trace}")
    feedback = (
        f"**{user_msg}!**\n"
        "An unexpected error occurred. Check the bot logs for details."
    )
    if len(feedback) > 2000:
        feedback = feedback[:1997] + "..."
    await interaction.followup.send(
        feedback,
        ephemeral=silent,
        allowed_mentions=discord.AllowedMentions.none(),
    )


def _group_channel_targets(
    subs: list[data.SubscriptionDict],
) -> dict[tuple[str, str], list[str]]:
    """Groups subscriptions by (platform, username), collecting event labels.

    Args:
        subs: List of SubscriptionDict entries for a channel.

    Returns:
        Mapping of (platform, username) to deduplicated event display labels.
    """
    grouped: dict[tuple[str, str], list[str]] = {}
    for sub in subs:
        key = (sub.get("platform", data.Platform.THREADS), sub["username"])
        events = grouped.setdefault(key, [])
        ev_label = utils.format_event_type_name(sub.get("event_type"))
        if ev_label and ev_label not in events:
            events.append(ev_label)
    return grouped


def _build_profile_url(platform: str, username: str) -> str:
    """Builds the canonical profile URL used as an autocomplete choice value.

    Args:
        platform: Normalized platform string.
        username: Cleaned lowercase username or handle.

    Returns:
        Canonical HTTPS profile URL.
    """
    if platform == data.Platform.INSTAGRAM:
        return f"https://www.instagram.com/{username}/"
    if platform == data.Platform.YOUTUBE:
        return f"https://www.youtube.com/@{username}"
    return f"https://www.threads.com/@{username}"


class Commands(commands.Cog):
    """Cog grouping all subscription configuration slash commands."""

    def __init__(
        self,
        bot: commands.Bot,
        data_store: data.DataStore | None = None,
    ) -> None:
        """Initializes the commands cog.

        Args:
            bot: The commands.Bot instance.
            data_store: Optional custom DataStore instance.
        """
        self.bot = bot
        self.db = data_store or data.get_data_store()

    async def autocomplete_username(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Helper to autocomplete username choice from active subscriptions.

        Deduplicates multi-event YouTube targets by (platform, username) so
        choice values remain unique and unambiguous.

        Args:
            interaction: The Discord interaction object.
            current: The current text typed by the user.

        Returns:
            A list of up to 25 autocompleted username choices.
        """
        grouped = _group_channel_targets(
            self.db.list_subscriptions(interaction.channel_id)
        )
        choices = []
        needle = current.lower()
        for (plat, user), events in grouped.items():
            display = self.db.get_display_name(user, platform=plat)
            ev_summary = ", ".join(events)
            plat_label = utils.format_platform_name(plat)
            tag = f"{plat_label} · {ev_summary}" if ev_summary else plat_label
            prefix = f"[{tag}] " if plat != data.Platform.THREADS else ""
            label = f"{prefix}{display} (@{user})"
            if len(label) > 100:
                label = label[:97] + "..."
            if (
                needle in user.lower()
                or needle in display.lower()
                or needle in plat.lower()
                or needle in ev_summary.lower()
            ):
                choices.append(
                    app_commands.Choice(
                        name=label, value=_build_profile_url(plat, user)
                    )
                )
        return choices[:25]

    async def autocomplete_message(
        self, _interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Helper to autocomplete message template options.

        Args:
            _interaction: The Discord interaction object (unused).
            current: The current text typed by the user.

        Returns:
            A list of matching message template choices.
        """
        return [
            app_commands.Choice(name=t, value=t)
            for t in config.NOTIFICATION_MESSAGE_TEMPLATES
            if current.lower() in t.lower()
        ][:25]

    @app_commands.command(
        name="subscribe",
        description="Subscribe to a Threads, Instagram, or YouTube channel.",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.default_permissions()
    @app_commands.describe(
        username=(
            "Username or URL "
            "(threads.net/@user, instagram.com/user, youtube.com/@handle)"
        ),
        message=(
            "Template: {name}, {text}, {preview_text}, {quoted_text}, "
            "{url}, {mention}, {time}"
        ),
        mention="The role or user to notify when a new post/stream is found",
        overwrite=(
            "Overwrite the existing subscription if one already exists "
            "(default: False)"
        ),
        include_media=(
            "Whether to include post media or YouTube thumbnail in "
            "notifications (default: False)"
        ),
        platform=(
            "The platform to subscribe to: Threads, Instagram, or YouTube "
            "(default: Threads)"
        ),
        event_type=(
            "YouTube event type: Live or Scheduled "
            "(default: Live; YouTube only)"
        ),
    )
    @app_commands.choices(
        platform=PLATFORM_CHOICES,
        event_type=EVENT_TYPE_CHOICES,
    )
    # pylint: disable=too-many-arguments,too-many-positional-arguments
    async def subscribe(
        self,
        interaction: discord.Interaction,
        username: str,
        message: str,
        mention: discord.Role | discord.Member | None = None,
        overwrite: bool = False,
        include_media: bool = False,
        platform: str = data.Platform.THREADS,
        event_type: str | None = None,
    ) -> None:
        """Subscribes the current channel to a user's new posts.

        Args:
            interaction: The Discord interaction object.
            username: The profile username or URL to subscribe to.
            message: Custom message template for notifications.
            mention: Optional user or role to ping on new post.
            overwrite: Whether to overwrite existing subscription.
            include_media: Whether to attach media galleries.
            platform: Social media platform ("threads", "instagram", or
                "youtube").
            event_type: Optional YouTube event type ("live" or "scheduled").
        """
        if template_err := _validate_message_template(message):
            await interaction.response.send_message(
                template_err, ephemeral=True
            )
            return

        detected_platform, clean_username = utils.parse_target_input(
            username, default_platform=platform, target_kind="profile"
        )
        platform = detected_platform or data.Platform.THREADS.value
        if not utils.is_valid_username(clean_username, platform):
            await interaction.response.send_message(
                "Error: Invalid username or profile URL.",
                ephemeral=True,
            )
            return

        norm_event = data.normalize_event_type(platform, event_type)
        sub_entry: data.SubscriptionDict = {
            "username": clean_username,
            "channel_id": interaction.channel_id,
            "server_id": interaction.guild_id,
            "message": message,
            "mention": mention.mention if mention else "",
            "include_media": include_media,
            "platform": platform,
            "event_type": norm_event,
        }
        if self.db.add_subscription(
            username=clean_username,
            channel_id=interaction.channel_id,
            server_id=interaction.guild_id,
            message=message,
            mention=sub_entry["mention"],
            overwrite=overwrite,
            include_media=include_media,
            platform=platform,
            event_type=norm_event,
        ):
            feedback = _format_subscription_notice(
                sub_entry,
                self.db.get_display_name(clean_username, platform=platform)
                or clean_username,
            )
        else:
            feedback = _format_duplicate_notice(
                clean_username, platform, event_type=norm_event
            )
        await interaction.response.send_message(feedback, ephemeral=True)
        await utils.log_interaction(
            interaction,
            username=clean_username,
            message=message,
            mention=mention,
            overwrite=overwrite,
            include_media=include_media,
            platform=platform,
            event_type=norm_event or None,
        )

    @subscribe.autocomplete("username")
    async def subscribe_username_auto(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Autocompletes username parameter for subscribe command.

        Args:
            interaction: The Discord interaction object.
            current: The current text typed by the user.

        Returns:
            A list of autocompleted username choices.
        """
        return await self.autocomplete_username(interaction, current)

    @subscribe.autocomplete("message")
    async def subscribe_message_auto(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Autocompletes message parameter for subscribe command.

        Args:
            interaction: The Discord interaction object.
            current: The current text typed by the user.

        Returns:
            A list of matching message template choices.
        """
        return await self.autocomplete_message(interaction, current)

    @app_commands.command(
        name="unsubscribe",
        description="Unsubscribe from a profile for the current channel.",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.default_permissions()
    @app_commands.describe(
        username=(
            "Username or URL "
            "(threads.net/@user, instagram.com/user, youtube.com/@handle)"
        ),
        platform="Platform filter: Threads, Instagram, or YouTube (optional)",
        event_type="YouTube event type filter: Live or Scheduled (optional)",
    )
    @app_commands.choices(
        platform=PLATFORM_CHOICES,
        event_type=EVENT_TYPE_CHOICES,
    )
    async def unsubscribe(
        self,
        interaction: discord.Interaction,
        username: str,
        platform: str | None = None,
        event_type: str | None = None,
    ) -> None:
        """Unsubscribes the current channel from a user's posts.

        Args:
            interaction: The Discord interaction object.
            username: The username to unsubscribe from.
            platform: Optional platform filter.
            event_type: Optional YouTube event type filter.
        """
        detected_platform, clean_username = utils.parse_target_input(
            username, default_platform=platform, target_kind="profile"
        )
        clean_username = clean_username.lower()
        if not utils.is_valid_username(clean_username, detected_platform):
            await interaction.response.send_message(
                "Error: Invalid username or profile URL.",
                ephemeral=True,
            )
            return

        success = self.db.remove_subscription(
            clean_username,
            interaction.channel_id,
            platform=detected_platform,
            event_type=event_type,
        )

        if success:
            await interaction.response.send_message(
                f"Unsubscribed from @{clean_username} in this channel.",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"No active subscription found for @{clean_username} in this "
                "channel.",
                ephemeral=True,
            )
        await utils.log_interaction(
            interaction,
            username=clean_username,
            platform=detected_platform,
            event_type=event_type,
        )

    @unsubscribe.autocomplete("username")
    async def unsubscribe_username_auto(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Autocompletes username parameter for unsubscribe command.

        Args:
            interaction: The Discord interaction object.
            current: The current text typed by the user.

        Returns:
            A list of autocompleted username choices.
        """
        return await self.autocomplete_username(interaction, current)

    @app_commands.command(
        name="list",
        description="List all subscriptions active in the current channel.",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.default_permissions()
    async def list_subs(self, interaction: discord.Interaction) -> None:
        """Lists active subscription configurations in the channel.

        Args:
            interaction: The Discord interaction object.
        """
        subs: list[data.SubscriptionDict] = self.db.list_subscriptions(
            interaction.channel_id
        )

        if not subs:
            await interaction.response.send_message(
                "No active subscriptions in this channel.", ephemeral=True
            )
        else:
            lines = ["**Active Subscriptions for this Channel:**"]
            for idx, sub in enumerate(subs):
                lines.append(_format_sub_item(self.db, idx, sub))

            chunks = _chunk_message_lines(lines)
            await interaction.response.send_message(chunks[0], ephemeral=True)
            for chunk in chunks[1:]:
                await interaction.followup.send(chunk, ephemeral=True)

        await utils.log_interaction(interaction)

    @app_commands.command(
        name="test",
        description="Trigger a test notification for a subscribed profile.",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.default_permissions()
    @app_commands.describe(
        username=(
            "Username or URL "
            "(threads.net/@user, instagram.com/user, youtube.com/@handle)"
        ),
        silent="If true, the test notification will be visible only to you",
        platform="Platform to test: Threads, Instagram, or YouTube (optional)",
        event_type="YouTube event type to test: Live or Scheduled (optional)",
    )
    @app_commands.choices(
        platform=PLATFORM_CHOICES,
        event_type=EVENT_TYPE_CHOICES,
    )
    async def test_notify(
        self,
        interaction: discord.Interaction,
        username: str,
        silent: bool,
        platform: str | None = None,
        event_type: str | None = None,
    ) -> None:
        """Scrapes and outputs a test message using active templates.

        Args:
            interaction: The Discord interaction object.
            username: The username to test.
            silent: Whether to send the test notification ephemerally.
            platform: Optional platform filter.
            event_type: Optional YouTube event type filter.
        """
        detected_platform, clean_username = utils.parse_target_input(
            username, default_platform=platform, target_kind="profile"
        )
        clean_username = clean_username.lower()
        if not utils.is_valid_username(clean_username, detected_platform):
            await interaction.response.send_message(
                "Error: Invalid username or profile URL.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=silent)
        await utils.log_interaction(
            interaction,
            username=clean_username,
            silent=silent,
            platform=detected_platform,
            event_type=event_type,
        )

        target_sub = _find_channel_sub(
            self.db,
            clean_username,
            interaction.channel_id,
            detected_platform,
            event_type=event_type,
        )
        if not target_sub:
            await interaction.followup.send(
                f"No subscription for @{clean_username} in this channel.",
                ephemeral=silent,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        actual_platform = target_sub.get("platform", data.Platform.THREADS)
        try:
            post = await _fetch_test_user_post(
                self.bot.browser, clean_username, target_sub
            )
            if not post:
                if actual_platform == data.Platform.YOUTUBE:
                    empty_msg = f"No streams found for @{clean_username}."
                else:
                    empty_msg = (
                        f"No posts found for @{clean_username} or profile was"
                        " not accessible."
                    )
                await interaction.followup.send(
                    empty_msg,
                    ephemeral=silent,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return

            display_name = post.get("display_name") or self.db.get_display_name(
                clean_username, platform=actual_platform
            )
            if self.db.get_subscriptions_for_user(
                clean_username, platform=actual_platform
            ):
                self.db.update_display_name(
                    clean_username, display_name, platform=actual_platform
                )

            await _send_post_notification(
                interaction, target_sub, post, display_name, silent
            )
        except scraper.RateLimitError as exc:
            await interaction.followup.send(
                f"Failed to fetch test post for @{clean_username}: "
                f"{exc.platform_name} is currently rate-limiting access. "
                "Please try again later.",
                ephemeral=silent,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:  # pylint: disable=broad-except
            await _send_error_feedback(
                interaction,
                f"Test command failed for @{clean_username}",
                f"Test Failed for @{clean_username}",
                silent,
            )

    @test_notify.autocomplete("username")
    async def test_username_auto(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Autocompletes username parameter for test command.

        Args:
            interaction: The Discord interaction object.
            current: The current text typed by the user.

        Returns:
            A list of autocompleted username choices.
        """
        return await self.autocomplete_username(interaction, current)

    @app_commands.command(
        name="post",
        description=(
            "Send a one-time test notification for a Threads, Instagram, "
            "or YouTube item."
        ),
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.default_permissions()
    @app_commands.describe(
        post_id=(
            "Post/video ID or URL "
            "(DH_eOgcSUww, instagram.com/p/..., youtu.be/...)"
        ),
        message=(
            "Template: {name}, {text}, {preview_text}, {quoted_text}, "
            "{url}, {mention}, {time}"
        ),
        mention="The role or user to notify",
        include_media=(
            "Whether to include post media or YouTube thumbnail in "
            "notifications (default: False)"
        ),
        silent="Whether to send the notification silently (default: False)",
        platform="Platform: Threads, Instagram, or YouTube (default: Threads)",
    )
    @app_commands.choices(platform=PLATFORM_CHOICES)
    # pylint: disable=too-many-arguments,too-many-positional-arguments
    async def test_post(
        self,
        interaction: discord.Interaction,
        post_id: str,
        message: str,
        mention: discord.Role | discord.Member | None = None,
        include_media: bool = False,
        silent: bool = False,
        platform: str = data.Platform.THREADS,
    ) -> None:
        """Sends a test notification for a specific post.

        Args:
            interaction: The Discord interaction object.
            post_id: The specific post ID, code, or post URL.
            message: Custom message template format.
            mention: Optional user or role to ping.
            include_media: Whether to attach media galleries.
            silent: Whether to send the notification ephemerally.
            platform: Social platform ("threads", "instagram", or "youtube").
        """
        if template_err := _validate_message_template(message):
            await interaction.response.send_message(
                template_err, ephemeral=True
            )
            return

        detected_platform, post_id = utils.parse_target_input(
            post_id, default_platform=platform, target_kind="post"
        )
        platform = detected_platform or data.Platform.THREADS.value
        if not utils.is_valid_post_id(post_id):
            await interaction.response.send_message(
                "Error: Invalid post ID or URL.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=silent)
        await utils.log_interaction(
            interaction,
            post_id=post_id,
            message=message,
            mention=mention,
            include_media=include_media,
            silent=silent,
            platform=platform,
        )

        try:
            post = await scraper.scrape_post_by_id(
                self.bot.browser, post_id, platform=platform
            )
            if not post:
                await interaction.followup.send(
                    f"No post found with ID/code: {post_id}",
                    ephemeral=silent,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return

            username = post["username"]
            display_name = post.get("display_name") or (
                self.db.get_display_name(username, platform=platform)
                if username
                else ""
            )
            if (
                username
                and display_name
                and self.db.get_subscriptions_for_user(
                    username, platform=platform
                )
            ):
                self.db.update_display_name(
                    username, display_name, platform=platform
                )

            sub: data.SubscriptionDict = {
                "username": username,
                "channel_id": interaction.channel_id,
                "server_id": interaction.guild_id,
                "message": message,
                "mention": mention.mention if mention else "",
                "include_media": include_media,
                "platform": platform,
            }
            await _send_post_notification(
                interaction, sub, post, display_name or username, silent
            )
        except scraper.RateLimitError as exc:
            await interaction.followup.send(
                f"Failed to fetch post {post_id}: {exc.platform_name} "
                "is currently rate-limiting access. Please try again later.",
                ephemeral=silent,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:  # pylint: disable=broad-except
            await _send_error_feedback(
                interaction,
                f"Post command failed for {post_id}",
                f"Test Failed for post {post_id}",
                silent,
            )

    @test_post.autocomplete("message")
    async def test_post_message_auto(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Autocompletes message parameter for post command.

        Args:
            interaction: The Discord interaction object.
            current: The current text typed by the user.

        Returns:
            A list of matching message template choices.
        """
        return await self.autocomplete_message(interaction, current)


async def setup(bot: commands.Bot) -> None:
    """Standard setup entrypoint for registering cogs in discord.py.

    Args:
        bot: The commands.Bot instance.
    """
    await bot.add_cog(Commands(bot))
