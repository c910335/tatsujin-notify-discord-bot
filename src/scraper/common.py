"""Common scraping and HTML/JSON extraction utilities."""

import asyncio
import contextlib
import inspect
import re
from collections.abc import AsyncIterator, Awaitable
from typing import Any
from urllib import parse

from playwright import async_api

import browser
import data

_SCRIPT_OPEN_RE = re.compile(r"<script\b[^<>]*>", re.IGNORECASE)
_SCRIPT_CLOSE_RE = re.compile(r"</script\s*>", re.IGNORECASE)
_JSON_TYPE_RE = re.compile(
    r"""\btype\s*=\s*(?:"application/json"|'application/json')""",
    re.IGNORECASE,
)


class RateLimitError(Exception):
    """Raised when a target platform blocks via HTTP 429 or login wall."""

    platform_name: str = "Platform"


def find_key_in_dict(obj: Any, target_key: str) -> list[Any]:
    """Recursively finds all values associated with a target key in a dict/list.

    Args:
        obj: The nested dictionary or list structure to search.
        target_key: The key string to look for.

    Returns:
        A list of all values associated with the target key.
    """
    results = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == target_key:
                results.append(v)
            else:
                results.extend(find_key_in_dict(v, target_key))
    elif isinstance(obj, list):
        for item in obj:
            results.extend(find_key_in_dict(item, target_key))
    return results


def as_str(value: Any) -> str:
    """Returns value if it is a str, otherwise an empty string.

    Args:
        value: Arbitrary external JSON value.

    Returns:
        The string value or an empty string.
    """
    return value if isinstance(value, str) else ""


def is_login_route(page_url: Any) -> bool:
    """Checks whether a URL points to a Meta login redirect route.

    Args:
        page_url: The current Playwright page URL string.

    Returns:
        True if the URL path points to /login or /accounts/login.
    """
    if not isinstance(page_url, str) or not page_url:
        return False
    path = parse.urlparse(page_url).path.rstrip("/").lower()
    return path in {"/login", "/accounts/login"}


def parse_unix_timestamp(raw_value: Any) -> int:
    """Normalizes an external Unix timestamp value to a non-negative int.

    Args:
        raw_value: Candidate timestamp (int, numeric str, or invalid).

    Returns:
        Positive integer epoch timestamp, or 0 if invalid or non-positive.
    """
    if isinstance(raw_value, bool) or raw_value is None:
        return 0
    if isinstance(raw_value, int):
        return raw_value if raw_value > 0 else 0
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if stripped.isascii() and stripped.isdigit():
            return int(stripped)
    return 0


def extract_json_scripts(html_content: str) -> list[str]:
    """Extracts application/json script tag blocks from HTML source.

    Uses disjoint linear open/close tag scans to avoid regex backtracking.

    Args:
        html_content: The rendered HTML page source.

    Returns:
        A list of script block strings found in the HTML.
    """
    results: list[str] = []
    pos = 0
    while True:
        open_match = _SCRIPT_OPEN_RE.search(html_content, pos)
        if open_match is None:
            break
        pos = open_match.end()
        if not _JSON_TYPE_RE.search(open_match.group(0)):
            continue
        close_match = _SCRIPT_CLOSE_RE.search(html_content, pos)
        if close_match is None:
            break
        results.append(html_content[pos : close_match.start()])
        pos = close_match.end()
    return results


def extract_single_media_url(media_obj: dict[str, Any]) -> str | None:
    """Extracts a single video or image URL from a media object.

    Prefers video over image when both are available.

    Args:
        media_obj: A raw media dictionary containing video_versions or
            image_versions2.

    Returns:
        The first video or image URL found, or None.
    """
    if not isinstance(media_obj, dict):
        return None
    videos = media_obj.get("video_versions")
    if isinstance(videos, list) and videos and isinstance(videos[0], dict):
        video_url = videos[0].get("url")
        if isinstance(video_url, str) and video_url:
            return video_url
    img_info = media_obj.get("image_versions2")
    img_versions = (
        img_info.get("candidates") if isinstance(img_info, dict) else None
    )
    if (
        isinstance(img_versions, list)
        and img_versions
        and isinstance(img_versions[0], dict)
    ):
        img_url = img_versions[0].get("url")
        if isinstance(img_url, str) and img_url:
            return img_url
    return None


def extract_media(post_data: dict[str, Any]) -> list[str]:
    """Extracts media candidate URLs (image/video) from a post.

    Checks carousel media first, then single-item media, and
    finally linked inline media as a fallback.

    Args:
        post_data: A raw post dictionary from the API payload.

    Returns:
        A list of media URLs found in the post.
    """
    media_urls: list[str] = []
    # 1. Carousel media
    carousel = post_data.get("carousel_media")
    if isinstance(carousel, list) and carousel:
        for c in carousel:
            url = extract_single_media_url(c)
            if url:
                media_urls.append(url)
    else:
        # 2. Single item (not carousel)
        url = extract_single_media_url(post_data)
        if url:
            media_urls.append(url)

    # 3. Linked inline media (e.g. video attachments or shared reels)
    if not media_urls:
        text_info = post_data.get("text_post_app_info")
        linked = (
            text_info.get("linked_inline_media")
            if isinstance(text_info, dict)
            else None
        )
        if isinstance(linked, dict):
            url = extract_single_media_url(linked)
            if url:
                media_urls.append(url)

    return media_urls


def get_numerical_id(post: data.PostDict) -> int:
    """Helper to extract numerical sequence ID prefix from a post ID.

    Args:
        post: The parsed post dictionary.

    Returns:
        The extracted numerical sequence ID as an integer, or 0 if not found.
    """
    post_id = str(post.get("id") or "")
    parts = post_id.split("_")
    if parts and parts[0].isascii() and parts[0].isdigit():
        return int(parts[0])
    return 0


async def safe_run[T](coro: Awaitable[T]) -> T | None:
    """Executes an awaitable, suppressing and logging Playwright/OS errors.

    Args:
        coro: The awaitable coroutine to execute.

    Returns:
        The result of the coroutine execution, or None if a Playwright or OS
        error occurs.
    """
    try:
        return await coro
    except (async_api.Error, OSError) as e:
        print(f"[Scraper Notice] Playwright operation warning: {e}")
        return None


async def wait_for_posts(page: async_api.Page) -> None:
    """Waits for post elements, triggering lazy-loading scroll if needed.

    Args:
        page: The Playwright page instance.
    """
    has_posts = await safe_run(
        page.wait_for_selector('a[href*="/post/"]', timeout=5000)
    )
    if not has_posts:
        await safe_run(page.evaluate("window.scrollBy(0, 500)"))
        has_posts = await safe_run(
            page.wait_for_selector('a[href*="/post/"]', timeout=3000)
        )
        if not has_posts:
            await safe_run(page.wait_for_timeout(1000))


async def dismiss_login_modal(page: async_api.Page) -> None:
    """Dismisses the login overlay modal if present.

    Args:
        page: The Playwright page instance.
    """
    await safe_run(page.keyboard.press("Escape"))
    await safe_run(page.wait_for_timeout(500))


@contextlib.asynccontextmanager
async def open_page(
    browser_inst: browser.Browser,
    url: str,
    *,
    rate_limit_error: type[RateLimitError] = RateLimitError,
) -> AsyncIterator[async_api.Page | None]:
    """Borrows a context, creates a page, and navigates to the given URL.

    Args:
        browser_inst: The shared Browser instance.
        url: The destination URL to navigate to.
        rate_limit_error: Exception class to raise on HTTP 429 responses.

    Yields:
        The loaded Page instance, or None if navigation failed.

    Raises:
        RateLimitError: (or rate_limit_error subclass) on HTTP 429 responses.
        async_api.Error: If browser launch, context creation, or page creation
            fails.
        OSError: If browser process startup fails at the OS level.
    """
    page_lock = getattr(browser_inst, "page_lock", None)
    lock_cm: contextlib.AbstractAsyncContextManager[object] = (
        page_lock
        if isinstance(page_lock, asyncio.Lock)
        else contextlib.nullcontext()
    )
    async with lock_cm:
        stack = contextlib.AsyncExitStack()
        context = await stack.enter_async_context(
            await browser_inst.new_context()
        )
        page: async_api.Page | None = None
        try:
            page = await context.new_page()
            nav_res = await safe_run(
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
            )
            if nav_res is None:
                yield None
            elif getattr(nav_res, "status", None) == 429:
                raise rate_limit_error(f"HTTP 429 Too Many Requests for {url}")
            else:
                yield page
                # Persist storage state only after a successful non-login
                # scrape
                save_fn = getattr(browser_inst, "save_storage_state", None)
                if save_fn is not None and not is_login_route(
                    getattr(page, "url", None)
                ):
                    try:
                        res = save_fn(context)
                        if inspect.isawaitable(res):
                            await res
                    except (async_api.Error, OSError) as e:
                        print(
                            "[Scraper Notice] Failed to save storage "
                            f"state: {e}"
                        )
        finally:
            if page is not None:
                await safe_run(page.close())
            await safe_run(stack.aclose())
