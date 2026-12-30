"""Helper utility functions for logging and message formatting."""

import re
from typing import Any, Literal
from urllib import parse

import aiohttp
import discord

import config
import data

INSTAGRAM_HOSTS = frozenset(
    {"instagram.com", "www.instagram.com", "m.instagram.com"}
)
THREADS_HOSTS = frozenset(
    {"threads.com", "www.threads.com", "threads.net", "www.threads.net"}
)
YOUTUBE_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
    }
)
YOUTU_BE_HOSTS = frozenset({"youtu.be", "www.youtu.be"})
PLATFORM_DISPLAY_NAMES: dict[str, str] = {
    data.Platform.THREADS.value: "Threads",
    data.Platform.INSTAGRAM.value: "Instagram",
    data.Platform.YOUTUBE.value: "YouTube",
}
EVENT_TYPE_DISPLAY_NAMES: dict[str, str] = {
    data.EventType.LIVE.value: "Live",
    data.EventType.SCHEDULED.value: "Scheduled",
}
RESERVED_INSTAGRAM_PATHS = frozenset(
    {
        "accounts",
        "explore",
        "p",
        "reel",
        "reels",
        "stories",
        "direct",
        "about",
        "legal",
        "developer",
    }
)
USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
YOUTUBE_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,30}$")
POST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PLACEHOLDER_RE = re.compile(
    r"\{(?:name|quoted_text|quoted_preview_text|"
    r"text|preview_text|url|mention|time)\}"
)
USER_MENTION_RE = re.compile(r"<@!?(\d+)>")
ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")


def format_platform_name(platform: str | data.Platform) -> str:
    """Formats a platform identifier into its human-readable display name.

    Args:
        platform: Platform enum or raw platform string.

    Returns:
        Formatted display name (e.g., "Threads", "Instagram", "YouTube").
    """
    key = str(platform).strip().lower()
    return PLATFORM_DISPLAY_NAMES.get(key, key.capitalize())


def format_event_type_name(event_type: str | data.EventType | None) -> str:
    """Formats an event type identifier into a display label.

    Args:
        event_type: EventType enum, string, or None.

    Returns:
        Formatted label (e.g., "Live", "Scheduled"), or "" if unset.
    """
    if not event_type:
        return ""
    key = str(event_type).strip().lower()
    return EVENT_TYPE_DISPLAY_NAMES.get(key, key.capitalize())


def is_valid_username(
    username: str, platform: str | data.Platform | None = None
) -> bool:
    """Validates a cleaned profile username against allowlist rules.

    Args:
        username: Cleaned username without leading '@'.
        platform: Optional social platform for reserved-path checks.

    Returns:
        True if the username is safe and syntactically valid.
    """
    if not username or not username.strip("."):
        return False
    normalized_platform = (
        str(platform).strip().lower() if platform is not None else None
    )
    if normalized_platform in (None, data.Platform.YOUTUBE):
        return bool(YOUTUBE_USERNAME_RE.fullmatch(username))
    if not USERNAME_RE.fullmatch(username):
        return False
    if (
        normalized_platform == data.Platform.INSTAGRAM
        and username.lower() in RESERVED_INSTAGRAM_PATHS
    ):
        return False
    return True


def is_valid_post_id(post_id: str) -> bool:
    """Validates a cleaned post shortcode/ID against allowlist rules.

    Args:
        post_id: Cleaned post shortcode or identifier.

    Returns:
        True if the post ID is safe and syntactically valid.
    """
    return bool(post_id and POST_ID_RE.fullmatch(post_id))


def _extract_from_instagram_path(path: str) -> tuple[str, str]:
    """Extracts (kind, identifier) from an Instagram URL path.

    Args:
        path: URL path component.

    Returns:
        Tuple of ('post'|'profile'|'', identifier).
    """
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return "", ""
    first = segments[0].lower()
    if first in {"p", "reel", "reels"} and len(segments) >= 2:
        return "post", segments[1]
    if first in RESERVED_INSTAGRAM_PATHS:
        return "", ""
    if len(segments) >= 3 and segments[1].lower() in {"p", "reel", "reels"}:
        return "post", segments[2]
    return "profile", segments[0].lstrip("@")


def _extract_from_threads_path(path: str) -> tuple[str, str]:
    """Extracts (kind, identifier) from a Threads URL path.

    Args:
        path: URL path component.

    Returns:
        Tuple of ('post'|'profile'|'', identifier).
    """
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return "", ""
    if (
        len(segments) >= 3
        and segments[0].startswith("@")
        and segments[1] == "post"
    ):
        return "post", segments[2]
    if len(segments) >= 2 and segments[0] in {"post", "t"}:
        return "post", segments[1]
    if segments[0].startswith("@"):
        return "profile", segments[0].lstrip("@")
    return "", ""


def _extract_from_youtube_path(path: str, query: str) -> tuple[str, str]:
    """Extracts (kind, identifier) from a YouTube URL path/query.

    Args:
        path: URL path component.
        query: URL query string component.

    Returns:
        Tuple of ('post'|'profile'|'', identifier).
    """
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return "", ""
    first = segments[0].lower()
    if first == "watch":
        video_ids = parse.parse_qs(query).get("v", [])
        return ("post", video_ids[0].strip()) if video_ids else ("", "")
    if first in {"live", "shorts", "embed"} and len(segments) >= 2:
        return "post", segments[1]
    if segments[0].startswith("@"):
        return "profile", segments[0].lstrip("@")
    return "", ""


def _extract_from_youtu_be_path(path: str) -> tuple[str, str]:
    """Extracts (kind, identifier) from a youtu.be short URL path.

    Args:
        path: URL path component.

    Returns:
        Tuple of ('post'|'', video ID).
    """
    segments = [seg for seg in path.split("/") if seg]
    return ("post", segments[0]) if segments else ("", "")


def _parse_known_host_url(
    parsed: parse.ParseResult,
    target_kind: Literal["any", "profile", "post"] = "any",
) -> tuple[str, str] | None:
    """Resolves a parsed URL for supported social platform hosts.

    Args:
        parsed: The urllib.parse.ParseResult for a candidate URL.
        target_kind: Optional expected URL kind ('any', 'profile', or 'post').

    Returns:
        A (platform, identifier) tuple if the host is recognized, else None.
    """
    host = (parsed.hostname or "").lower()
    if host in INSTAGRAM_HOSTS:
        plat = data.Platform.INSTAGRAM.value
        kind, ident = _extract_from_instagram_path(parsed.path)
    elif host in THREADS_HOSTS:
        plat = data.Platform.THREADS.value
        kind, ident = _extract_from_threads_path(parsed.path)
    elif host in YOUTUBE_HOSTS:
        plat = data.Platform.YOUTUBE.value
        kind, ident = _extract_from_youtube_path(parsed.path, parsed.query)
    elif host in YOUTU_BE_HOSTS:
        plat = data.Platform.YOUTUBE.value
        kind, ident = _extract_from_youtu_be_path(parsed.path)
    else:
        return None
    if target_kind not in ("any", kind):
        return plat, ""
    return plat, ident


def parse_target_input(
    raw_input: str,
    default_platform: str | data.Platform | None = data.Platform.THREADS,
    *,
    target_kind: Literal["any", "profile", "post"] = "any",
) -> tuple[str | None, str]:
    """Parses a raw input string (username or URL) into (platform, identifier).

    Supports Threads, Instagram, and YouTube profile URLs, post/video URLs,
    and handles. Validates URL hostnames via urllib.parse to prevent domain
    spoofing.

    Args:
        raw_input: The raw string entered by the user.
        default_platform: Default platform when input is not a recognized URL.
        target_kind: Expected URL target kind ('any', 'profile', or 'post').

    Returns:
        A tuple of (platform, identifier).
    """
    fallback = (
        str(default_platform).strip().lower()
        if default_platform is not None
        else None
    )
    cleaned = raw_input.strip()
    if not cleaned:
        return fallback, ""

    has_scheme = cleaned.lower().startswith(("http://", "https://"))
    if has_scheme or "/" in cleaned:
        candidate = cleaned if has_scheme else f"https://{cleaned}"
        try:
            parsed = parse.urlparse(candidate)
        except ValueError:
            return fallback, ""
        resolved = _parse_known_host_url(parsed, target_kind=target_kind)
        if resolved is not None:
            return resolved
        if has_scheme:
            return fallback, ""

    bare = cleaned.lstrip("@").strip().rstrip("/")
    return fallback, bare


def build_allowed_mentions(mention: str) -> discord.AllowedMentions:
    """Builds strict AllowedMentions permitting only the configured target.

    Prevents @everyone, @here, or arbitrary pings from untrusted post content.

    Args:
        mention: Configured subscription mention string (e.g. '<@&123>').

    Returns:
        A configured discord.AllowedMentions instance.
    """
    if not mention:
        return discord.AllowedMentions.none()

    roles = [
        discord.Object(id=int(match.group(1)))
        for match in ROLE_MENTION_RE.finditer(mention)
    ]
    users = [
        discord.Object(id=int(match.group(1)))
        for match in USER_MENTION_RE.finditer(mention)
    ]
    return discord.AllowedMentions(
        everyone=False,
        users=users if users else False,
        roles=roles if roles else False,
    )


async def log_interaction(
    interaction: discord.Interaction, **extra_options: Any
) -> None:
    """Logs slash command invocations to console and admin channel.

    Args:
        interaction: The Discord interaction object.
        **extra_options: Key-value parameters passed to the slash command.
    """
    server_part = f":{interaction.guild_id}" if interaction.guild_id else ""
    options_str = ", ".join(f"{k}: {v}" for k, v in extra_options.items())
    print(
        f"{interaction.user.name}@{interaction.channel_id}{server_part}: "
        f"/{interaction.command.name} {options_str}"
    )

    if config.ADMIN_CHANNEL_ID:
        try:
            channel = interaction.client.get_channel(config.ADMIN_CHANNEL_ID)
            if not channel:
                channel = await interaction.client.fetch_channel(
                    config.ADMIN_CHANNEL_ID
                )
            safe_opts = repr(extra_options).replace("`", "'")
            msg = (
                f"**[Command Log]** {interaction.user.name} "
                f"({interaction.user.mention}) "
                f"ran `/{interaction.command.name}` "
                f"in <#{interaction.channel_id}>. Options: `{safe_opts}`"
            )
            if len(msg) > 2000:
                msg = msg[:1997] + "..."
            await channel.send(
                msg, allowed_mentions=discord.AllowedMentions.none()
            )
        except (discord.DiscordException, aiohttp.ClientError, OSError) as e:
            print(f"Failed to log to admin channel: {e}")


def format_duration(seconds: int | float) -> str:
    """Formats a duration in seconds into a human-readable string.

    Examples:
        3600 -> "1h"
        5400 -> "1h 30m"
        1800 -> "30m"
        45 -> "45s"

    Args:
        seconds: Duration in seconds.

    Returns:
        Human-readable duration string.
    """
    total_seconds = max(0, int(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    parts: list[str] = []
    if hours > 0:
        parts.append(f"{hours}h")
    if minutes > 0:
        parts.append(f"{minutes}m")
    if secs > 0 or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def get_preview_text(text: str) -> str:
    """Generates a preview of the post text.

    Truncates the text to at most 100 characters and 3 lines,
    appending '...' when truncated. A line break is added
    before '...' only if the first omitted character is itself
    a line break.

    Args:
        text: The full post text to preview.

    Returns:
        A truncated preview string, or empty string if the
        input is empty.
    """
    if not text:
        return ""
    lines = text.split("\n")
    has_more_lines = len(lines) > 3
    selected_lines = lines[:3]
    joined_text = "\n".join(selected_lines)
    if len(joined_text) > 100:
        ellipsis = "\n..." if joined_text[100] == "\n" else "..."
        return joined_text[:100] + ellipsis
    if has_more_lines:
        return joined_text + "\n..."
    return joined_text


def _quote_text(text: str) -> str:
    """Wraps text in per-line Discord blockquote markers.

    Each line is prefixed with '> '. Leading and trailing
    newlines are added so the blockquote never shares a line
    with surrounding content.

    Args:
        text: The text to quote.

    Returns:
        The quoted text with surrounding newlines, or empty
        string if the input is empty or whitespace-only.
    """
    if not text.strip():
        return ""
    quoted = "\n".join(f"> {line}" for line in text.splitlines())
    return f"\n{quoted}\n"


def _resolve_post_url(platform: str, post: data.PostDict) -> str:
    """Resolves the canonical notification URL for a scraped post.

    Args:
        platform: Normalized lowercase platform string.
        post: The scraped post dictionary.

    Returns:
        The resolved post or video URL string.
    """
    if post.get("url"):
        return str(post["url"])
    if platform == data.Platform.YOUTUBE:
        return f"https://youtu.be/{post['code']}"
    if platform == data.Platform.INSTAGRAM:
        return f"https://www.instagram.com/p/{post['code']}/"
    if post.get("username"):
        return (
            f"https://www.threads.com/@{post['username']}/post/{post['code']}"
        )
    return f"https://www.threads.com/post/{post['code']}"


def format_notification(
    sub: data.SubscriptionDict, post: data.PostDict, display_name: str
) -> str:
    """Formats the notification message for live and test alerts.

    Performs single-pass placeholder substitution and escapes Discord mentions
    in untrusted post text and display names.

    Args:
        sub: The subscription configuration dictionary.
        post: The scraped post dictionary.
        display_name: The display name of the poster.

    Returns:
        The formatted notification message payload string.
    """
    mention_str = sub["mention"] if sub.get("mention") else ""
    platform = str(sub.get("platform", "threads")).strip().lower()
    url = _resolve_post_url(platform, post)

    message_template = sub["message"]
    if mention_str and "{mention}" not in message_template:
        message_template = f"{mention_str} {message_template}"

    safe_text = discord.utils.escape_mentions(post.get("text") or "")
    preview_text = get_preview_text(safe_text)
    raw_ts = post.get("timestamp")
    ts_str = (
        f"<t:{raw_ts}:F>"
        if isinstance(raw_ts, int)
        and not isinstance(raw_ts, bool)
        and raw_ts > 0
        else ""
    )
    replacements = {
        "{name}": discord.utils.escape_mentions(display_name),
        "{quoted_text}": _quote_text(safe_text),
        "{quoted_preview_text}": _quote_text(preview_text),
        "{text}": safe_text,
        "{preview_text}": preview_text,
        "{url}": url,
        "{mention}": mention_str,
        "{time}": ts_str,
    }
    msg = PLACEHOLDER_RE.sub(
        lambda match: replacements[match.group(0)], message_template
    ).strip()

    if "{url}" not in sub["message"]:
        msg = f"{url}\n{msg}"

    media_urls = post.get("media_urls") or []
    if sub.get("include_media", False) and len(media_urls) > 10:
        omitted = len(media_urls) - 10
        msg = (
            f"{msg}\n*(Note: {omitted} additional media items were omitted "
            "due to Discord limitations)*"
        )

    if len(msg) > 2000:
        msg = msg[:1997] + "..."

    return msg


def get_media_gallery_view(
    sub: data.SubscriptionDict, post: data.PostDict, payload: str
) -> discord.ui.LayoutView | None:
    """Creates a discord.ui.LayoutView with a MediaGallery if media is enabled.

    The gallery is created only if media URLs are present.

    Args:
        sub: The subscription configuration dictionary.
        post: The scraped post dictionary.
        payload: The formatted text message content.

    Returns:
        A LayoutView containing the TextDisplay and MediaGallery, or None.
    """
    if not sub.get("include_media", False):
        return None

    media_urls = post.get("media_urls") or []
    if not media_urls:
        return None

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay(payload))

    gallery = discord.ui.MediaGallery()
    # Discord media gallery supports up to 10 items
    for url in media_urls[:10]:
        gallery.add_item(media=url)

    view.add_item(gallery)
    return view
