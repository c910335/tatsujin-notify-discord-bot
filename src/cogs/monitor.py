"""Background monitoring task for active subscriptions."""

import asyncio
import random
import time
import traceback

import aiohttp
import discord
from discord.ext import commands, tasks

import config
import data
import scraper
import utils

YOUTUBE_CHECK_DELAY_SECONDS = 2.0


class Monitor(commands.Cog):
    """Cog managing per-platform background polling loops and error alerts."""

    def __init__(
        self,
        bot: commands.Bot,
        data_store: data.DataStore | None = None,
    ) -> None:
        """Initializes the monitor cog and starts per-platform polling tasks.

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
        self.threads_loop.start()
        self.instagram_loop.start()
        self.youtube_loop.start()

    async def cog_unload(self) -> None:
        """Stops all platform polling tasks when the cog is unloaded."""
        self.threads_loop.cancel()
        self.instagram_loop.cancel()
        self.youtube_loop.cancel()

    def _get_cooldown_remaining(self, platform: str | data.Platform) -> float:
        """Returns remaining rate-limit cooldown seconds for a platform.

        Args:
            platform: Social platform string or enum.

        Returns:
            Remaining cooldown seconds (> 0.0 if active, else 0.0).
        """
        if platform == data.Platform.INSTAGRAM:
            until = self.instagram_cooldown_until
        elif platform == data.Platform.THREADS:
            until = self.threads_cooldown_until
        else:
            return 0.0
        return max(0.0, until - time.monotonic())

    def _get_platform_rest_seconds(
        self, platform: str | data.Platform
    ) -> float:
        """Computes jittered rest duration after a platform cycle completes.

        Args:
            platform: Social platform string or enum.

        Returns:
            Rest duration in seconds (at least 10.0).
        """
        if platform == data.Platform.YOUTUBE:
            base = float(config.YOUTUBE_HEARTBEAT_DELAY_SECONDS)
            max_jitter = min(config.HEARTBEAT_JITTER_SECONDS, base / 4.0)
        elif platform == data.Platform.INSTAGRAM:
            base = float(config.INSTAGRAM_HEARTBEAT_DELAY_SECONDS)
            max_jitter = config.HEARTBEAT_JITTER_SECONDS
        else:
            base = float(config.THREADS_HEARTBEAT_DELAY_SECONDS)
            max_jitter = config.HEARTBEAT_JITTER_SECONDS
        jitter = (
            random.uniform(-max_jitter, max_jitter) if max_jitter > 0 else 0.0
        )
        return max(10.0, base + jitter)

    async def _run_platform_cycle(self, platform: data.Platform) -> None:
        """Runs one polling cycle for a single platform and sleeps afterward.

        Args:
            platform: The target social platform to poll.
        """
        cooldown_rem = self._get_cooldown_remaining(platform)
        if cooldown_rem > 0:
            await asyncio.sleep(cooldown_rem)
            return

        plat_name = utils.format_platform_name(platform)
        targets = [
            username
            for plat, username in sorted(self.db.get_unique_targets())
            if plat == platform
        ]
        if targets:
            print(f"[{plat_name}] Heartbeat check started.")
            for username in targets:
                if self._get_cooldown_remaining(platform) > 0:
                    break
                try:
                    await self._check_profile(username, platform=platform)
                except Exception:  # pylint: disable=broad-except
                    error_trace = traceback.format_exc()
                    print(
                        f"Error checking updates for @{username}:\n"
                        f"{error_trace}"
                    )
                    err_label = (
                        f"Error scraping @{username}:\n"
                        if platform == data.Platform.THREADS
                        else f"Error scraping {plat_name} @{username}:\n"
                    )
                    await self.report_error(
                        f"{err_label}```\n{error_trace[:1800]}\n```"
                    )
            print(f"[{plat_name}] Heartbeat check done.")

        rest_seconds = self._get_platform_rest_seconds(platform)
        cooldown_rem = self._get_cooldown_remaining(platform)
        await asyncio.sleep(max(rest_seconds, cooldown_rem))

    @tasks.loop(seconds=0)
    async def threads_loop(self) -> None:
        """Background polling loop for Threads subscriptions."""
        await self._run_platform_cycle(data.Platform.THREADS)

    @tasks.loop(seconds=0)
    async def instagram_loop(self) -> None:
        """Background polling loop for Instagram subscriptions."""
        await self._run_platform_cycle(data.Platform.INSTAGRAM)

    @tasks.loop(seconds=0)
    async def youtube_loop(self) -> None:
        """Background polling loop for YouTube subscriptions."""
        await self._run_platform_cycle(data.Platform.YOUTUBE)

    @threads_loop.before_loop
    @instagram_loop.before_loop
    @youtube_loop.before_loop
    async def before_monitor(self) -> None:
        """Awaits ready state before launching each platform polling loop."""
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

        Args:
            username: The Instagram username to check.

        Returns:
            True if Instagram is currently in rate-limit cooldown.
        """
        remaining = self._get_cooldown_remaining(data.Platform.INSTAGRAM)
        if remaining > 0:
            rem_str = utils.format_duration(remaining)
            print(
                f"[Instagram Anti-Bot] Skipping @{username} "
                f"(rate-limit cooldown, {rem_str} remaining)."
            )
            return True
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
        remaining = self._get_cooldown_remaining(data.Platform.THREADS)
        if remaining > 0:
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

        Raises:
            playwright.async_api.Error: If Instagram media enrichment browser
                context or page creation fails.
            OSError: If browser process startup fails at the OS level.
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

        Raises:
            scraper.YouTubeScrapeError: If watch-page verification fails for an
                upcoming scheduled stream.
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

        Raises:
            scraper.YouTubeScrapeError: If fetching /streams or verifying an
                upcoming scheduled stream fails.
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
        await asyncio.sleep(YOUTUBE_CHECK_DELAY_SECONDS)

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

        Raises:
            scraper.YouTubeScrapeError: If YouTube stream scraping fails.
            playwright.async_api.Error: If browser launch, context, or page
                creation fails.
            OSError: If browser process startup fails at the OS level.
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

        if not self.db.get_subscriptions_for_user(username, platform=platform):
            self._reset_rate_limit_cooldown(platform)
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

        self._reset_rate_limit_cooldown(platform)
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
                except (
                    discord.DiscordException,
                    aiohttp.ClientError,
                    OSError,
                ) as e:
                    print(f"Failed to fetch channel {sub['channel_id']}: {e}")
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
            except (
                discord.DiscordException,
                aiohttp.ClientError,
                OSError,
            ) as e:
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
        except (discord.DiscordException, aiohttp.ClientError, OSError) as e:
            print(f"Failed to report error to admin channel: {e}")


async def setup(bot: commands.Bot) -> None:
    """Standard setup entrypoint for registering cogs in discord.py.

    Args:
        bot: The commands.Bot instance.
    """
    await bot.add_cog(Monitor(bot))
