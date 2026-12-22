"""Background monitoring task for active subscriptions."""

import asyncio
import random
import time
import traceback

import discord
from discord.ext import commands, tasks

import config
import data
import scraper
import utils


class Monitor(commands.Cog):
    """Cog managing background polling loops and admin error reporting."""

    def __init__(
        self,
        bot: commands.Bot,
        data_store: data.DataStore | None = None,
    ) -> None:
        """Initializes the monitor cog and starts the polling task.

        Args:
            bot: The commands.Bot instance.
            data_store: Optional custom DataStore instance.
        """
        self.bot = bot
        self.db = data_store or data.get_data_store()
        self.instagram_cooldown_until: float = 0.0
        self.current_instagram_cooldown: float = float(
            config.RATE_LIMIT_COOLDOWN_SECONDS
        )
        self.threads_cooldown_until: float = 0.0
        self.current_threads_cooldown: float = float(
            config.RATE_LIMIT_COOLDOWN_SECONDS
        )
        self.last_checked_times: dict[tuple[str, str], float] = {}
        self.monitor_loop.start()

    async def cog_unload(self) -> None:
        """Stops the heartbeat loop task when the cog is unloaded."""
        self.monitor_loop.cancel()

    @tasks.loop(seconds=0)
    async def monitor_loop(self) -> None:
        """Background monitoring task to poll public Profiles for updates."""
        print("Heartbeat check started.")
        targets = self.db.get_unique_targets()
        active_ig_keys = {
            (username, data.Platform.INSTAGRAM)
            for platform, username in targets
            if platform == data.Platform.INSTAGRAM
        }
        for stale_key in list(self.last_checked_times):
            if stale_key not in active_ig_keys:
                del self.last_checked_times[stale_key]

        for platform, username in sorted(targets):
            try:
                await self._check_profile(username, platform=platform)
            except Exception:  # pylint: disable=broad-except
                error_trace = traceback.format_exc()
                print(f"Error checking updates for @{username}:\n{error_trace}")
                plat_name = utils.format_platform_name(platform)
                err_label = (
                    f"Error scraping @{username}:\n"
                    if platform == data.Platform.THREADS
                    else f"Error scraping {plat_name} @{username}:\n"
                )
                await self.report_error(
                    f"{err_label}```\n{error_trace[:1800]}\n```"
                )

        print("Heartbeat check done.")
        jitter = (
            random.uniform(
                -config.HEARTBEAT_JITTER_SECONDS,
                config.HEARTBEAT_JITTER_SECONDS,
            )
            if config.HEARTBEAT_JITTER_SECONDS > 0
            else 0.0
        )
        rest_seconds = max(10.0, config.HEARTBEAT_DELAY_SECONDS + jitter)
        await asyncio.sleep(rest_seconds)

    @monitor_loop.before_loop
    async def before_monitor(self) -> None:
        """Awaits ready state before launching the check loop."""
        await self.bot.wait_until_ready()

    async def _sleep_with_jitter(self) -> None:
        """Sleeps for CHECK_DELAY_SECONDS plus random jitter."""
        jitter = (
            random.uniform(0.0, config.CHECK_JITTER_SECONDS)
            if config.CHECK_JITTER_SECONDS > 0
            else 0.0
        )
        await asyncio.sleep(config.CHECK_DELAY_SECONDS + jitter)

    def _should_skip_instagram(self, username: str) -> bool:
        """Determines if an Instagram profile check should be skipped.

        Checks both the rate-limit cooldown and check interval timers using
        a monotonic clock.

        Args:
            username: The Instagram username to check.

        Returns:
            True if the check should be skipped, False otherwise.
        """
        now = time.monotonic()
        if now < self.instagram_cooldown_until:
            remaining = self.instagram_cooldown_until - now
            rem_str = utils.format_duration(remaining)
            print(
                f"[Instagram Anti-Bot] Skipping @{username} "
                f"(rate-limit cooldown, {rem_str} remaining)."
            )
            return True

        key = (username, data.Platform.INSTAGRAM)
        last_checked = self.last_checked_times.get(key)
        if last_checked is not None:
            elapsed = now - last_checked
            if elapsed < config.INSTAGRAM_CHECK_INTERVAL_SECONDS:
                remaining = config.INSTAGRAM_CHECK_INTERVAL_SECONDS - elapsed
                rem_str = utils.format_duration(remaining)
                print(
                    f"[Instagram Interval] Skipping @{username} "
                    f"({rem_str} remaining before next check)."
                )
                return True

        self.last_checked_times[key] = now
        return False

    async def _handle_instagram_rate_limit(
        self, username: str, exc: Exception
    ) -> None:
        """Handles Instagram rate-limiting with exponential backoff.

        Args:
            username: The profile username that encountered the rate limit.
            exc: The caught rate limit exception.
        """
        effective_cooldown = min(
            self.current_instagram_cooldown,
            float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS),
        )
        self.instagram_cooldown_until = time.monotonic() + effective_cooldown
        cooldown_str = utils.format_duration(effective_cooldown)
        warning_msg = (
            f"[Instagram Anti-Bot] Rate limit / login wall detected "
            f"for @{username}: {exc}. Pausing Instagram checks for "
            f"{cooldown_str}."
        )
        print(warning_msg)
        await self.report_error(f"⚠️ {warning_msg}")
        self.current_instagram_cooldown = min(
            float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS),
            effective_cooldown * 2.0,
        )

    def _should_skip_threads(self, username: str) -> bool:
        """Determines if a Threads profile check should be skipped.

        Args:
            username: The Threads username to check.

        Returns:
            True if Threads is currently in rate-limit cooldown.
        """
        now = time.monotonic()
        if now < self.threads_cooldown_until:
            remaining = self.threads_cooldown_until - now
            rem_str = utils.format_duration(remaining)
            print(
                f"[Threads Anti-Bot] Skipping @{username} "
                f"(rate-limit cooldown, {rem_str} remaining)."
            )
            return True
        return False

    async def _handle_threads_rate_limit(
        self, username: str, exc: Exception
    ) -> None:
        """Handles Threads rate-limiting with exponential backoff.

        Args:
            username: The profile username that encountered the rate limit.
            exc: The caught rate limit exception.
        """
        effective_cooldown = min(
            self.current_threads_cooldown,
            float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS),
        )
        self.threads_cooldown_until = time.monotonic() + effective_cooldown
        cooldown_str = utils.format_duration(effective_cooldown)
        warning_msg = (
            f"[Threads Anti-Bot] Rate limit / login wall detected "
            f"for @{username}: {exc}. Pausing Threads checks for "
            f"{cooldown_str}."
        )
        print(warning_msg)
        await self.report_error(f"⚠️ {warning_msg}")
        self.current_threads_cooldown = min(
            float(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS),
            effective_cooldown * 2.0,
        )

    async def _process_new_post(
        self,
        username: str,
        post: data.PostDict,
        display_name: str,
        platform: str | data.Platform,
    ) -> bool:
        """Enriches, notifies, and marks a single new post as seen.

        Args:
            username: The profile username.
            post: The scraped new post dictionary.
            display_name: Resolved author display name.
            platform: Social platform string or enum.

        Returns:
            True to continue processing remaining new posts, False to abort
            (e.g., on unsubscribe or Instagram rate limit).
        """
        subs = self.db.get_subscriptions_for_user(username, platform=platform)
        if not subs:
            return False

        if (
            platform == data.Platform.INSTAGRAM
            and any(s.get("include_media", False) for s in subs)
            and len(post.get("media_urls", [])) <= 1
        ):
            try:
                detailed_post = await scraper.scrape_post_by_id(
                    self.bot.browser,
                    post["code"],
                    platform=data.Platform.INSTAGRAM,
                )
                if detailed_post and detailed_post.get("media_urls"):
                    post["media_urls"] = detailed_post["media_urls"]
            except scraper.InstagramRateLimitError as e:
                await self._handle_instagram_rate_limit(username, e)
                return False

        if not self.db.get_subscriptions_for_user(username, platform=platform):
            return False
        await self._send_alerts(username, post, display_name, platform=platform)
        if not self.db.get_subscriptions_for_user(username, platform=platform):
            return False
        self.db.mark_post_seen(username, post["id"], platform=platform)
        return True

    async def _process_youtube_event(
        self,
        username: str,
        event_type: str,
        items: list[data.PostDict],
        display_name: str,
    ) -> None:
        """Seeds or notifies a single YouTube event stream (live/scheduled).

        Args:
            username: The normalized YouTube channel handle.
            event_type: YouTube event type ('live' or 'scheduled').
            items: Candidate stream PostDict entries from /streams.
            display_name: Resolved channel display name.
        """
        if not self.db.get_subscriptions_for_user(
            username, platform=data.Platform.YOUTUBE, event_type=event_type
        ):
            return

        if not self.db.has_seen_posts_entry(
            username, platform=data.Platform.YOUTUBE, event_type=event_type
        ):
            print(
                f"Initializing seen posts cache for YouTube @{username} "
                f"({event_type}) with {len(items)} existing items."
            )
            self.db.init_user_seen_posts(
                username,
                [p["id"] for p in items],
                platform=data.Platform.YOUTUBE,
                event_type=event_type,
            )
            return

        new_items = [
            p
            for p in reversed(items)
            if not self.db.is_post_seen(
                username,
                p["id"],
                platform=data.Platform.YOUTUBE,
                event_type=event_type,
            )
        ]
        for post in new_items:
            if not self.db.get_subscriptions_for_user(
                username, platform=data.Platform.YOUTUBE, event_type=event_type
            ):
                return
            if event_type == data.EventType.SCHEDULED:
                verified = await scraper.scrape_youtube_upcoming_post_by_id(
                    post["code"]
                )
                if verified is None:
                    if self.db.get_subscriptions_for_user(
                        username,
                        platform=data.Platform.YOUTUBE,
                        event_type=event_type,
                    ):
                        self.db.mark_post_seen(
                            username,
                            post["id"],
                            platform=data.Platform.YOUTUBE,
                            event_type=event_type,
                        )
                    continue
                post_to_send = {
                    **post,
                    "text": verified["text"] or post["text"],
                    "timestamp": verified["timestamp"] or post["timestamp"],
                    "display_name": verified["display_name"] or display_name,
                    "media_urls": verified["media_urls"] or post["media_urls"],
                }
            else:
                post_to_send = await scraper.enrich_youtube_post(post)
            if not self.db.get_subscriptions_for_user(
                username, platform=data.Platform.YOUTUBE, event_type=event_type
            ):
                return
            await self._send_alerts(
                username,
                post_to_send,
                post_to_send["display_name"] or display_name,
                platform=data.Platform.YOUTUBE,
                event_type=event_type,
            )
            if not self.db.get_subscriptions_for_user(
                username, platform=data.Platform.YOUTUBE, event_type=event_type
            ):
                return
            self.db.mark_post_seen(
                username,
                post["id"],
                platform=data.Platform.YOUTUBE,
                event_type=event_type,
            )

    async def _check_youtube_profile(self, username: str) -> None:
        """Checks a YouTube channel once for both live and scheduled streams.

        Args:
            username: Normalized YouTube channel handle.
        """
        print(f"Checking updates for YouTube profile: @{username}")
        streams = await scraper.scrape_youtube_streams(username)
        live_items = streams[data.EventType.LIVE.value]
        scheduled_items = streams[data.EventType.SCHEDULED.value]
        all_items = live_items or scheduled_items
        display_name = (
            all_items[0].get("display_name") or username
            if all_items
            else username
        )
        if all_items and self.db.get_subscriptions_for_user(
            username, platform=data.Platform.YOUTUBE
        ):
            self.db.update_display_name(
                username, display_name, platform=data.Platform.YOUTUBE
            )

        for event_type in (
            data.EventType.LIVE.value,
            data.EventType.SCHEDULED.value,
        ):
            await self._process_youtube_event(
                username, event_type, streams[event_type], display_name
            )
        await self._sleep_with_jitter()

    def _should_skip_profile(
        self, username: str, platform: str | data.Platform
    ) -> bool:
        """Checks whether a profile poll should be skipped for rate limiting.

        Args:
            username: The profile username to check.
            platform: Social platform string or enum.

        Returns:
            True if the profile should be skipped during this heartbeat.
        """
        if platform == data.Platform.INSTAGRAM:
            return self._should_skip_instagram(username)
        return self._should_skip_threads(username)

    async def _handle_rate_limit(
        self, username: str, exc: scraper.RateLimitError
    ) -> None:
        """Dispatches a platform rate-limit exception to its backoff handler.

        Args:
            username: The profile username that encountered the rate limit.
            exc: The caught RateLimitError subclass instance.
        """
        if isinstance(exc, scraper.InstagramRateLimitError):
            await self._handle_instagram_rate_limit(username, exc)
        else:
            await self._handle_threads_rate_limit(username, exc)

    def _reset_rate_limit_cooldown(self, platform: str | data.Platform) -> None:
        """Resets exponential backoff to base cooldown after a non-empty fetch.

        Args:
            platform: Social platform string or enum.
        """
        if platform == data.Platform.INSTAGRAM:
            self.current_instagram_cooldown = float(
                config.RATE_LIMIT_COOLDOWN_SECONDS
            )
        else:
            self.current_threads_cooldown = float(
                config.RATE_LIMIT_COOLDOWN_SECONDS
            )

    async def _check_profile(
        self,
        username: str,
        platform: str | data.Platform = data.Platform.THREADS,
    ) -> None:
        """Processes a single profile check for new posts.

        Args:
            username: The username profile to check.
            platform: Social platform (Platform.THREADS, Platform.INSTAGRAM,
                or Platform.YOUTUBE).
        """
        if platform == data.Platform.YOUTUBE:
            await self._check_youtube_profile(username)
            return

        if self._should_skip_profile(username, platform):
            return

        print(
            f"Checking updates for {utils.format_platform_name(platform)} "
            f"profile: @{username}"
        )
        try:
            posts: list[data.PostDict] = await scraper.scrape_user_posts(
                self.bot.browser, username, platform=platform
            )
        except scraper.RateLimitError as e:
            await self._handle_rate_limit(username, e)
            return

        if not posts:
            print(f"No posts found for @{username}, skipping.")
            await self._sleep_with_jitter()
            return

        self._reset_rate_limit_cooldown(platform)

        if not self.db.get_subscriptions_for_user(username, platform=platform):
            await self._sleep_with_jitter()
            return

        display_name = posts[0].get("display_name") or username
        self.db.update_display_name(username, display_name, platform=platform)

        post_ids = [p["id"] for p in posts]

        # Newly tracked user: initialize seen cache without notifying
        if not self.db.has_seen_posts_entry(username, platform=platform):
            print(
                f"Initializing seen posts cache for @{username} "
                f"({display_name}) with {len(post_ids)} existing posts."
            )
            self.db.init_user_seen_posts(username, post_ids, platform=platform)
        else:
            # Find new posts (oldest first)
            new_posts = [
                p
                for p in reversed(posts)
                if not self.db.is_post_seen(
                    username, p["id"], platform=platform
                )
            ]

            for post in new_posts:
                should_continue = await self._process_new_post(
                    username, post, display_name, platform
                )
                if not should_continue:
                    return

        await self._sleep_with_jitter()

    async def _send_alerts(
        self,
        username: str,
        post: data.PostDict,
        display_name: str,
        platform: str | data.Platform = data.Platform.THREADS,
        event_type: str | data.EventType | None = None,
    ) -> None:
        """Sends notifications to all channels subscribed to a user's new post.

        Args:
            username: The profile username.
            post: The scraped post dictionary.
            display_name: The display name of the poster.
            platform: The social platform ("threads", "instagram", or
                "youtube").
            event_type: Optional event type filter for YouTube subscriptions.
        """
        print(f"New post from {display_name} (@{username}): {post['url']}")
        for sub in self.db.get_subscriptions_for_user(
            username, platform=platform, event_type=event_type
        ):
            channel = self.bot.get_channel(sub["channel_id"])
            if not channel:
                try:
                    channel = await self.bot.fetch_channel(sub["channel_id"])
                except discord.DiscordException:
                    continue

            payload = utils.format_notification(sub, post, display_name)
            view = utils.get_media_gallery_view(sub, post, payload)
            allowed_mentions = utils.build_allowed_mentions(
                sub.get("mention", "")
            )
            try:
                if view is not None:
                    await channel.send(
                        view=view, allowed_mentions=allowed_mentions
                    )
                else:
                    await channel.send(
                        payload, allowed_mentions=allowed_mentions
                    )
                print(
                    f"Sent notification to channel {sub['channel_id']} "
                    f"for post {post['url']}"
                )
            except (discord.DiscordException, OSError) as e:
                print(f"Failed to send to channel {sub['channel_id']}: {e}")

    async def report_error(self, message: str) -> None:
        """Sends traceback error reports to the admin channel.

        Args:
            message: The formatted error report text.
        """
        if not config.ADMIN_CHANNEL_ID:
            return
        try:
            channel = self.bot.get_channel(config.ADMIN_CHANNEL_ID)
            if not channel:
                channel = await self.bot.fetch_channel(config.ADMIN_CHANNEL_ID)
            bounded = message[:1997] + "..." if len(message) > 2000 else message
            await channel.send(
                bounded, allowed_mentions=discord.AllowedMentions.none()
            )
        except (discord.DiscordException, OSError) as e:
            print(f"Failed to report error to admin channel: {e}")


async def setup(bot: commands.Bot) -> None:
    """Standard setup entrypoint for registering cogs in discord.py.

    Args:
        bot: The commands.Bot instance.
    """
    await bot.add_cog(Monitor(bot))
