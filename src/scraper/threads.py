"""Threads scraping and HTML extraction logic."""

import json
from typing import Any
from urllib import parse

from playwright import async_api

import browser
import data
from scraper import common


class ThreadsRateLimitError(common.RateLimitError):
    """Raised when Threads blocks via HTTP 429 or login redirect."""

    platform_name: str = "Threads"


def _handle_threads_login_redirect(page_url: Any, source_url: str) -> bool:
    """Handles a Threads login redirect, raising only on rate-limit walls.

    Plain `/login/?next=...` redirects occur for banned, private, or
    nonexistent accounts and return True so the caller skips without
    triggering global backoff. Redirects containing `is_from_rle` raise
    ThreadsRateLimitError.

    Args:
        page_url: Current Playwright page URL.
        source_url: Originally requested Threads URL for diagnostics.

    Returns:
        True if redirected to a non-rate-limit login page, False otherwise.

    Raises:
        ThreadsRateLimitError: If the login redirect carries `is_from_rle`.
    """
    if not common.is_login_route(page_url):
        return False
    query_params = parse.parse_qs(
        parse.urlparse(page_url).query, keep_blank_values=True
    )
    if any(k.lower() == "is_from_rle" for k in query_params):
        raise ThreadsRateLimitError(
            f"Threads redirected to rate-limit login wall: {page_url}"
        )
    print(
        f"[Threads Scraper] Redirected to login for {source_url} "
        "(account may be private, suspended, or unavailable)."
    )
    return True


def _parse_post(post_data: dict[str, Any]) -> data.PostDict | None:
    """Parses a raw post dictionary into a structured PostDict.

    Args:
        post_data: A raw post dictionary from the Threads API JSON payload.

    Returns:
        A PostDict with extracted fields, or None if the input is invalid or
        missing a post ID or shortcode.
    """
    if not isinstance(post_data, dict):
        return None
    post_id = post_data.get("id")
    code = post_data.get("code")
    if not post_id or not code:
        return None

    post_id_str = str(post_id)
    code_str = str(code)
    raw_user = post_data.get("user")
    user = raw_user if isinstance(raw_user, dict) else {}
    username = common.as_str(user.get("username"))
    display_name = common.as_str(user.get("full_name")) or username
    timestamp = common.parse_unix_timestamp(post_data.get("taken_at"))

    raw_caption = post_data.get("caption")
    caption = raw_caption if isinstance(raw_caption, dict) else {}
    text = common.as_str(caption.get("text"))

    media_urls = common.extract_media(post_data)

    return {
        "id": post_id_str,
        "code": code_str,
        "username": username,
        "display_name": display_name,
        "text": text,
        "timestamp": timestamp,
        "url": (
            f"https://www.threads.com/@{username}/post/{code_str}"
            if username
            else None
        ),
        "media_urls": media_urls,
    }


def _extract_posts_from_data_dict(
    data_dict: dict[str, Any],
    unique_posts: dict[str, data.PostDict],
) -> None:
    """Extracts posts from decoded JSON dictionary into unique_posts.

    Args:
        data_dict: The decoded JSON dictionary.
        unique_posts: Dictionary of unique posts keyed by post ID.
    """
    thread_items_lists = common.find_key_in_dict(data_dict, "thread_items")
    for items_list in thread_items_lists:
        if not isinstance(items_list, list):
            continue
        for item in items_list:
            if not isinstance(item, dict) or "post" not in item:
                continue
            parsed = _parse_post(item["post"])
            if parsed:
                unique_posts[parsed["id"]] = parsed

    media_items = common.find_key_in_dict(data_dict, "media")
    for media in media_items:
        parsed = _parse_post(media)
        if parsed:
            existing = unique_posts.get(parsed["id"])
            if not existing or (not existing["text"] and parsed["text"]):
                unique_posts[parsed["id"]] = parsed


def extract_threads_posts_from_html(
    html_content: str,
) -> list[data.PostDict]:
    """Extracts post information from application/json blocks in HTML.

    Args:
        html_content: The fully rendered HTML page source.

    Returns:
        A list of parsed post dictionaries sorted by publication timestamp
        descending.
    """
    json_scripts = common.extract_json_scripts(html_content)
    unique_posts: dict[str, data.PostDict] = {}

    for script_content in json_scripts:
        script_content = script_content.strip()
        if not script_content:
            continue
        try:
            data_dict = json.loads(script_content)
            _extract_posts_from_data_dict(data_dict, unique_posts)
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            # Ignore parsing errors from unexpected API payload structures.
            pass

    sorted_posts = sorted(
        unique_posts.values(),
        key=lambda x: (x["timestamp"] or 0, common.get_numerical_id(x)),
        reverse=True,
    )
    return sorted_posts


async def _extract_posts_with_retry(
    page: async_api.Page,
) -> list[data.PostDict]:
    """Extracts posts from page HTML, performing a scroll retry if empty.

    Args:
        page: The Playwright page instance.

    Returns:
        A list of extracted post dictionaries.
    """
    content = await common.safe_run(page.content()) or ""
    posts = extract_threads_posts_from_html(content)

    if not posts:
        await common.safe_run(page.evaluate("window.scrollBy(0, 500)"))
        await common.safe_run(page.wait_for_timeout(1500))
        content = await common.safe_run(page.content()) or ""
        posts = extract_threads_posts_from_html(content)

    return posts or []


async def _scrape_threads_page_and_extract_posts(
    browser_inst: browser.Browser, url: str
) -> list[data.PostDict]:
    """Borrows a BrowserContext, navigates to URL, and extracts posts.

    Args:
        browser_inst: The shared Browser instance to borrow contexts from.
        url: The full Threads URL to navigate to.

    Returns:
        A list of parsed post dictionaries from the page.

    Raises:
        ThreadsRateLimitError: If Threads returns HTTP 429 or a rate-limit
            login redirect (is_from_rle).
        async_api.Error: If browser launch, context, or page creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    async with common.open_page(
        browser_inst, url, rate_limit_error=ThreadsRateLimitError
    ) as page:
        if page is None:
            return []

        if _handle_threads_login_redirect(page.url, url):
            return []

        await common.wait_for_posts(page)
        await common.dismiss_login_modal(page)
        posts = await _extract_posts_with_retry(page)
        if not posts and _handle_threads_login_redirect(page.url, url):
            return []
        return posts


async def scrape_threads_user_posts(
    browser_inst: browser.Browser,
    username: str,
) -> list[data.PostDict]:
    """Scrapes posts for a Threads user profile.

    Args:
        browser_inst: The shared Browser instance to borrow contexts from.
        username: The username profile to scrape.

    Returns:
        A list of scraped post dictionaries belonging to the user.

    Raises:
        ThreadsRateLimitError: If Threads returns HTTP 429 or redirects to a
            login wall.
        async_api.Error: If browser launch, context, or page creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    url = f"https://www.threads.com/@{username}"
    posts = await _scrape_threads_page_and_extract_posts(browser_inst, url)

    # Filter posts to ensure we only return posts of the target user
    return [
        p
        for p in posts
        if p["username"] and p["username"].lower() == username.lower()
    ]


async def scrape_threads_post_by_id(
    browser_inst: browser.Browser,
    post_id: str,
) -> data.PostDict | None:
    """Scrapes a specific Threads post by its ID/code.

    Args:
        browser_inst: The shared Browser instance to borrow contexts from.
        post_id: The shortcode of the post (e.g. "DH_eOgcSUww").

    Returns:
        The scraped post dictionary, or None if not found.

    Raises:
        ThreadsRateLimitError: If Threads returns HTTP 429 or redirects to a
            login wall.
        async_api.Error: If browser launch, context, or page creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    url = f"https://www.threads.com/post/{post_id}"
    posts = await _scrape_threads_page_and_extract_posts(browser_inst, url)

    for p in posts:
        if p["code"] == post_id:
            return p
    return None
