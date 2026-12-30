"""Instagram scraping and HTML extraction logic."""

import json
from typing import Any
from urllib import parse

import browser
import data
from scraper import common


class InstagramRateLimitError(common.RateLimitError):
    """Raised when Instagram blocks via rate limit or login redirect."""

    platform_name: str = "Instagram"


def _as_dict(value: Any) -> dict[str, Any]:
    """Returns value if it is a dict, otherwise an empty dict.

    Args:
        value: Arbitrary JSON value.

    Returns:
        The dictionary itself or an empty dict.
    """
    return value if isinstance(value, dict) else {}


def _decode_instagram_timestamp(pk: int | str | None) -> int:
    """Decodes Unix timestamp in seconds from an Instagram Snowflake media PK.

    Args:
        pk: The media PK (string, int, or None).

    Returns:
        The Unix epoch timestamp in seconds, or 0 if invalid.
    """
    if not pk or isinstance(pk, bool):
        return 0
    pk_str = str(pk)
    if pk_str.isascii() and pk_str.isdigit():
        ms = (int(pk_str) >> 23) + 1314220021000
        return ms // 1000
    return 0


def _is_instagram_login_redirect(page_url: Any) -> bool:
    """Checks whether an Instagram URL redirected to a login or rate-limit wall.

    Args:
        page_url: Current Playwright page URL string.

    Returns:
        True if the URL points to /accounts/login or carries an is_from_rle
        query parameter.
    """
    if not isinstance(page_url, str) or not page_url:
        return False
    parsed = parse.urlparse(page_url)
    if parsed.path.rstrip("/").lower() == "/accounts/login":
        return True
    query_params = parse.parse_qs(parsed.query, keep_blank_values=True)
    return any(k.lower() == "is_from_rle" for k in query_params)


def _check_instagram_rate_limit(page_url: Any, content: str = "") -> None:
    """Raises InstagramRateLimitError if URL or HTML indicates a rate limit.

    Args:
        page_url: Current Playwright page URL.
        content: Optional rendered HTML content.

    Raises:
        InstagramRateLimitError: If redirected to login or require_login text
            is detected.
    """
    if _is_instagram_login_redirect(page_url):
        raise InstagramRateLimitError(
            f"Instagram redirected to login wall / rate limit: {page_url}"
        )
    if "require_login" in content and "Please wait a few minutes" in content:
        raise InstagramRateLimitError(
            "Instagram API returned require_login rate limit message"
        )


def _extract_profile_info_from_scripts(
    json_scripts: list[str], target_username: str | None
) -> tuple[str | None, str | None]:
    """Extracts display name and username from application/json blocks.

    Args:
        json_scripts: List of JSON script tag contents from the HTML page.
        target_username: Target profile username fallback.

    Returns:
        A tuple of (full_name, username), where either element may be None.
    """
    profile_display_name: str | None = None
    resolved_username = target_username

    for script in json_scripts:
        if "xig_user_by_username" not in script:
            continue
        try:
            data_dict = json.loads(script)
            user_matches = common.find_key_in_dict(
                data_dict, "xig_user_by_username"
            )
            for user_obj in user_matches:
                if isinstance(user_obj, dict):
                    fn = common.as_str(user_obj.get("full_name"))
                    un = common.as_str(user_obj.get("username"))
                    if fn and not profile_display_name:
                        profile_display_name = fn
                    if un and not resolved_username:
                        resolved_username = un
        except (json.JSONDecodeError, KeyError, TypeError):
            pass

    return profile_display_name, resolved_username


def _parse_instagram_timeline_node(
    node: dict[str, Any],
    user_obj: dict[str, Any],
    resolved_username: str | None,
    profile_display_name: str | None,
) -> data.PostDict | None:
    """Parses a single Instagram timeline node into a PostDict.

    Args:
        node: The raw timeline post node dictionary.
        user_obj: The enclosing user metadata dictionary.
        resolved_username: Fallback resolved profile username.
        profile_display_name: Fallback profile display name.

    Returns:
        A normalized PostDict instance, or None if essential fields are missing.
    """
    pk = node.get("pk")
    code = common.as_str(node.get("code"))
    if not pk or not code:
        return None
    node_user = _as_dict(node.get("user"))
    user_pk = node_user.get("pk") or user_obj.get("pk")
    username = (
        common.as_str(node_user.get("username"))
        or common.as_str(user_obj.get("username"))
        or resolved_username
        or ""
    )
    display_uri = node.get("display_uri")
    return {
        "id": f"{pk}_{user_pk}" if user_pk else str(pk),
        "code": code,
        "url": f"https://www.instagram.com/p/{code}/",
        "username": username,
        "display_name": (
            profile_display_name
            or common.as_str(user_obj.get("full_name"))
            or username
        ),
        "text": common.as_str(_as_dict(node.get("caption")).get("text")),
        "timestamp": _decode_instagram_timestamp(pk),
        "media_urls": (
            [display_uri]
            if isinstance(display_uri, str) and display_uri
            else []
        ),
    }


def extract_instagram_posts_from_html(
    html_content: str, target_username: str | None = None
) -> list[data.PostDict]:
    """Extracts Instagram posts from application/json blocks in page HTML.

    Args:
        html_content: The rendered HTML page source.
        target_username: Optional target username to fallback to.

    Returns:
        A list of parsed PostDict objects sorted by timestamp descending.
    """
    json_scripts = common.extract_json_scripts(html_content)

    profile_name, res_user = _extract_profile_info_from_scripts(
        json_scripts, target_username
    )

    unique_posts: dict[str, data.PostDict] = {}
    for script in json_scripts:
        if "xig_user_by_username" not in script:
            continue
        try:
            data_dict = json.loads(script)
            for user_obj in common.find_key_in_dict(
                data_dict, "xig_user_by_username"
            ):
                if not isinstance(user_obj, dict):
                    continue
                raw_timeline = user_obj.get(
                    "polaris_ordered_timeline_connection"
                )
                timeline = (
                    raw_timeline if isinstance(raw_timeline, dict) else {}
                )
                edges = timeline.get("edges")
                for edge in edges if isinstance(edges, list) else []:
                    if not isinstance(edge, dict):
                        continue
                    node = edge.get("node")
                    if not isinstance(node, dict):
                        continue
                    post = _parse_instagram_timeline_node(
                        node, user_obj, res_user, profile_name
                    )
                    if post and post["id"] not in unique_posts:
                        unique_posts[post["id"]] = post
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            pass

    return sorted(
        unique_posts.values(),
        key=lambda x: (x["timestamp"] or 0, common.get_numerical_id(x)),
        reverse=True,
    )


def _find_instagram_post_candidates(
    obj: Any, target_code: str
) -> list[dict[str, Any]]:
    """Recursively searches for post objects matching target_code.

    Args:
        obj: The arbitrary parsed JSON object (dict, list, or primitive).
        target_code: The Instagram post shortcode to search for.

    Returns:
        A list of matching candidate post dictionaries.
    """
    res: list[dict[str, Any]] = []
    if isinstance(obj, dict):
        has_post_attrs = any(
            k in obj
            for k in (
                "caption",
                "pk",
                "image_versions2",
                "carousel_media",
                "user",
            )
        )
        if obj.get("code") == target_code and has_post_attrs:
            res.append(obj)
        for v in obj.values():
            res.extend(_find_instagram_post_candidates(v, target_code))
    elif isinstance(obj, list):
        for item in obj:
            res.extend(_find_instagram_post_candidates(item, target_code))
    return res


def _score_instagram_post(p: dict[str, Any]) -> tuple[int, int, int]:
    """Scores an Instagram post candidate by completeness of data.

    Args:
        p: The candidate post dictionary.

    Returns:
        A tuple of (has_media, has_user, len(p)) for sorting priority.
    """
    has_media = (
        1
        if (
            p.get("carousel_media")
            or p.get("image_versions2")
            or p.get("video_versions")
        )
        else 0
    )
    has_user = (
        1
        if (isinstance(p.get("user"), dict) and p["user"].get("username"))
        else 0
    )
    return (has_media, has_user, len(p))


def _build_instagram_single_post(
    best: dict[str, Any], target_code: str
) -> data.PostDict:
    """Constructs a PostDict from the best matched Instagram candidate.

    Args:
        best: The highest-scoring candidate post dictionary.
        target_code: The target post shortcode fallback.

    Returns:
        A normalized PostDict instance.
    """
    pk = best.get("pk")
    code = common.as_str(best.get("code")) or target_code
    user = _as_dict(best.get("user"))
    username = common.as_str(user.get("username"))
    timestamp = common.parse_unix_timestamp(best.get("taken_at"))
    if not timestamp and pk:
        timestamp = _decode_instagram_timestamp(pk)

    media_urls = common.extract_media(best)
    display_uri = best.get("display_uri")
    if not media_urls and isinstance(display_uri, str) and display_uri:
        media_urls = [display_uri]

    user_pk = user.get("pk")
    return {
        "id": f"{pk}_{user_pk}" if pk and user_pk else str(pk or code),
        "code": code,
        "url": f"https://www.instagram.com/p/{code}/",
        "username": username,
        "display_name": common.as_str(user.get("full_name")) or username,
        "text": common.as_str(_as_dict(best.get("caption")).get("text")),
        "timestamp": timestamp,
        "media_urls": media_urls,
    }


def extract_instagram_single_post_from_html(
    html_content: str, target_code: str
) -> data.PostDict | None:
    """Extracts a specific Instagram post from page HTML.

    Args:
        html_content: The rendered HTML page source.
        target_code: The Instagram post shortcode (e.g. "DdEo7DPG8x2").

    Returns:
        The extracted PostDict, or None if not found.
    """
    json_scripts = common.extract_json_scripts(html_content)

    candidates: list[dict[str, Any]] = []
    for script in json_scripts:
        if target_code not in script:
            continue
        try:
            data_dict = json.loads(script)
            candidates.extend(
                _find_instagram_post_candidates(data_dict, target_code)
            )
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            pass

    if not candidates:
        return None

    best = max(candidates, key=_score_instagram_post)
    return _build_instagram_single_post(best, target_code)


async def _scrape_instagram_page_and_extract_posts(
    browser_inst: browser.Browser, url: str, target_username: str | None = None
) -> list[data.PostDict]:
    """Navigates to Instagram profile URL and extracts posts.

    Args:
        browser_inst: The shared Browser instance.
        url: The Instagram profile URL.
        target_username: Optional target username.

    Returns:
        A list of extracted post dictionaries.

    Raises:
        InstagramRateLimitError: If Instagram redirects to login / rate limits.
        playwright.async_api.Error: If browser launch, context, or page
            creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    async with common.open_page(
        browser_inst, url, rate_limit_error=InstagramRateLimitError
    ) as page:
        if page is None:
            return []

        _check_instagram_rate_limit(page.url)

        await common.dismiss_login_modal(page)
        content = await common.safe_run(page.content()) or ""
        _check_instagram_rate_limit(page.url, content)

        posts = extract_instagram_posts_from_html(
            content, target_username=target_username
        )

        if not posts:
            await common.safe_run(page.evaluate("window.scrollBy(0, 500)"))
            await common.safe_run(page.wait_for_timeout(1000))
            content = await common.safe_run(page.content()) or ""
            _check_instagram_rate_limit(page.url, content)
            posts = extract_instagram_posts_from_html(
                content, target_username=target_username
            )

        return posts or []


async def _scrape_instagram_post_page(
    browser_inst: browser.Browser, url: str, target_code: str
) -> data.PostDict | None:
    """Navigates to an Instagram post URL and extracts post details.

    Args:
        browser_inst: The shared Browser instance.
        url: The Instagram post URL.
        target_code: The post shortcode.

    Returns:
        The extracted post dictionary, or None if not found.

    Raises:
        InstagramRateLimitError: If Instagram redirects to login / rate limits.
        playwright.async_api.Error: If browser launch, context, or page
            creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    async with common.open_page(
        browser_inst, url, rate_limit_error=InstagramRateLimitError
    ) as page:
        if page is None:
            return None

        _check_instagram_rate_limit(page.url)

        await common.dismiss_login_modal(page)
        content = await common.safe_run(page.content()) or ""
        _check_instagram_rate_limit(page.url, content)
        return extract_instagram_single_post_from_html(content, target_code)


async def scrape_instagram_user_posts(
    browser_inst: browser.Browser,
    username: str,
) -> list[data.PostDict]:
    """Scrapes posts for an Instagram user profile.

    Args:
        browser_inst: The shared Browser instance to borrow contexts from.
        username: The Instagram username to scrape.

    Returns:
        A list of scraped post dictionaries belonging to the user.

    Raises:
        InstagramRateLimitError: If Instagram redirects to login / rate limits.
        playwright.async_api.Error: If browser launch, context, or page
            creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    url = f"https://www.instagram.com/{username}/"
    posts = await _scrape_instagram_page_and_extract_posts(
        browser_inst, url, target_username=username
    )
    return [
        p
        for p in posts
        if p["username"] and p["username"].lower() == username.lower()
    ]


async def scrape_instagram_post_by_id(
    browser_inst: browser.Browser,
    post_id: str,
) -> data.PostDict | None:
    """Scrapes a specific Instagram post by its shortcode.

    Args:
        browser_inst: The shared Browser instance to borrow contexts from.
        post_id: The shortcode of the post (e.g. "DdEo7DPG8x2").

    Returns:
        The scraped post dictionary, or None if not found.

    Raises:
        InstagramRateLimitError: If Instagram redirects to login / rate limits.
        playwright.async_api.Error: If browser launch, context, or page
            creation fails.
        OSError: If browser process startup fails at the OS level.
    """
    url = f"https://www.instagram.com/p/{post_id}/"
    return await _scrape_instagram_post_page(
        browser_inst, url, target_code=post_id
    )
