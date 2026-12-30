"""Web scraper package for Threads, Instagram, and YouTube."""

import browser
import data
from scraper import common, instagram, threads, youtube
from scraper.common import (
    RateLimitError,
    dismiss_login_modal,
    extract_json_scripts,
    extract_media,
    extract_single_media_url,
    find_key_in_dict,
    get_numerical_id,
    open_page,
    safe_run,
    wait_for_posts,
)
from scraper.instagram import (
    InstagramRateLimitError,
    extract_instagram_posts_from_html,
    extract_instagram_single_post_from_html,
    scrape_instagram_post_by_id,
    scrape_instagram_user_posts,
)
from scraper.threads import (
    ThreadsRateLimitError,
    extract_threads_posts_from_html,
    scrape_threads_post_by_id,
    scrape_threads_user_posts,
)
from scraper.youtube import (
    YouTubeScrapeError,
    enrich_youtube_post,
    extract_youtube_live_streams_from_html,
    extract_youtube_post_from_html,
    extract_youtube_streams_from_html,
    extract_youtube_upcoming_post_from_html,
    extract_yt_json_object,
    scrape_youtube_live_streams,
    scrape_youtube_post_by_id,
    scrape_youtube_streams,
    scrape_youtube_test_stream,
    scrape_youtube_upcoming_post_by_id,
)


async def scrape_user_posts(
    browser_inst: browser.Browser,
    username: str,
    platform: str | data.Platform = data.Platform.THREADS,
) -> list[data.PostDict]:
    """Scrapes latest posts or live streams for a user profile.

    Args:
        browser_inst: The shared Browser instance to borrow contexts from
            (unused for YouTube).
        username: The username profile to scrape.
        platform: The social platform (Platform.THREADS, Platform.INSTAGRAM,
            or Platform.YOUTUBE).

    Returns:
        A list of scraped post dictionaries belonging to the user.

    Raises:
        ThreadsRateLimitError: If Threads returns HTTP 429 or login wall.
        InstagramRateLimitError: If Instagram redirects to login / rate limits.
        YouTubeScrapeError: If YouTube HTTP fetching or parsing fails.
        playwright.async_api.Error: If browser launch, context, or page
            creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    normalized = str(platform).strip().lower()
    if normalized == data.Platform.YOUTUBE:
        return await scrape_youtube_live_streams(username)
    if normalized == data.Platform.INSTAGRAM:
        return await scrape_instagram_user_posts(browser_inst, username)
    return await scrape_threads_user_posts(browser_inst, username)


async def scrape_post_by_id(
    browser_inst: browser.Browser,
    post_id: str,
    platform: str | data.Platform = data.Platform.THREADS,
) -> data.PostDict | None:
    """Scrapes a specific post or video by its ID/code.

    Args:
        browser_inst: The shared Browser instance to borrow contexts from
            (unused for YouTube).
        post_id: The shortcode or video ID of the post (e.g. "DH_eOgcSUww").
        platform: The social platform (Platform.THREADS, Platform.INSTAGRAM,
            or Platform.YOUTUBE).

    Returns:
        The scraped post dictionary, or None if not found.

    Raises:
        ThreadsRateLimitError: If Threads returns HTTP 429 or login wall.
        InstagramRateLimitError: If Instagram redirects to login / rate limits.
        YouTubeScrapeError: If YouTube HTTP fetching fails.
        playwright.async_api.Error: If browser launch, context, or page
            creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    normalized = str(platform).strip().lower()
    if normalized == data.Platform.YOUTUBE:
        return await scrape_youtube_post_by_id(post_id)
    if normalized == data.Platform.INSTAGRAM:
        return await scrape_instagram_post_by_id(browser_inst, post_id)
    return await scrape_threads_post_by_id(browser_inst, post_id)


__all__ = [
    "common",
    "threads",
    "instagram",
    "youtube",
    "RateLimitError",
    "ThreadsRateLimitError",
    "InstagramRateLimitError",
    "YouTubeScrapeError",
    "find_key_in_dict",
    "extract_json_scripts",
    "extract_single_media_url",
    "extract_media",
    "get_numerical_id",
    "safe_run",
    "wait_for_posts",
    "dismiss_login_modal",
    "open_page",
    "extract_threads_posts_from_html",
    "extract_instagram_posts_from_html",
    "extract_instagram_single_post_from_html",
    "extract_yt_json_object",
    "extract_youtube_live_streams_from_html",
    "extract_youtube_streams_from_html",
    "extract_youtube_post_from_html",
    "extract_youtube_upcoming_post_from_html",
    "scrape_user_posts",
    "scrape_post_by_id",
    "scrape_threads_user_posts",
    "scrape_threads_post_by_id",
    "scrape_instagram_user_posts",
    "scrape_instagram_post_by_id",
    "scrape_youtube_live_streams",
    "scrape_youtube_streams",
    "scrape_youtube_test_stream",
    "scrape_youtube_post_by_id",
    "scrape_youtube_upcoming_post_by_id",
    "enrich_youtube_post",
]
