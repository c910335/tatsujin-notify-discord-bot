"""YouTube live stream, scheduled stream, and video scraper using aiohttp."""

import datetime
import json
import re
from typing import Any
from urllib import parse

import aiohttp

import data

YOUTUBE_REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/134.0.0.0 Safari/537.36"
    ),
}
YOUTUBE_COOKIES = {"SOCS": "CAI"}
YOUTUBE_TIMEOUT_SECONDS = 20
LIVE_BADGE_STYLE = "THUMBNAIL_OVERLAY_BADGE_STYLE_LIVE"
LEGACY_LIVE_BADGE_STYLE = "BADGE_STYLE_TYPE_LIVE_NOW"
ENDED_STREAM_KEY = "ended"
_DURATION_TEXT_RE = re.compile(r"^\d+(?::\d{2}){1,2}$")
_SCRIPT_OPEN_RE = re.compile(r"<script\b[^<>]*>", re.IGNORECASE)
_SCRIPT_CLOSE_RE = re.compile(r"</script\s*>", re.IGNORECASE)


class YouTubeScrapeError(Exception):
    """Raised when fetching or parsing YouTube page data fails."""


def _get_dict(obj: Any, *keys: str) -> dict[str, Any]:
    """Safely traverses nested dicts, returning {} on null or type mismatch.

    Args:
        obj: Starting JSON value.
        *keys: Sequence of dictionary keys to traverse.

    Returns:
        The nested dictionary if present, otherwise an empty dictionary.
    """
    cur: Any = obj
    for key in keys:
        if not isinstance(cur, dict):
            return {}
        cur = cur.get(key)
    return cur if isinstance(cur, dict) else {}


def _get_list(obj: Any, *keys: str) -> list[Any]:
    """Safely traverses nested dicts to a list, returning [] on mismatch.

    Args:
        obj: Starting JSON value.
        *keys: Sequence of dictionary keys to traverse.

    Returns:
        The nested list if present, otherwise an empty list.
    """
    cur: Any = obj
    for key in keys:
        if not isinstance(cur, dict):
            return []
        cur = cur.get(key)
    return cur if isinstance(cur, list) else []


def extract_yt_json_object(html: str, marker: str) -> dict[str, Any] | None:
    """Extracts a balanced JSON object immediately following a JS marker.

    Skips only whitespace after the marker so a null/string assignment cannot
    accidentally decode an unrelated JSON object later in the HTML.

    Args:
        html: Raw HTML page source.
        marker: JavaScript prefix preceding the JSON object (e.g.
            'var ytInitialData =').

    Returns:
        Parsed dictionary if found and valid, otherwise None.
    """
    decoder = json.JSONDecoder()
    search_pos = 0
    while (idx := html.find(marker, search_pos)) != -1:
        pos = idx + len(marker)
        search_pos = pos
        while pos < len(html) and html[pos].isspace():
            pos += 1
        if pos >= len(html) or html[pos] != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(html, pos)
        except json.JSONDecodeError:
            continue
        return obj
    return None


def _extract_script_json_by_id(
    html: str, script_id: str
) -> dict[str, Any] | None:
    """Extracts a JSON object embedded inside a <script id="..."> tag.

    YouTube's canary frontend serves initial payloads via
    `<script id="yt-initial-data" type="application/json">{...}</script>`
    rather than inline `var ytInitialData = {...};` assignments. Uses disjoint
    linear scans to guarantee O(N) runtime with zero regex backtracking.

    Args:
        html: Raw HTML page source.
        script_id: The HTML id attribute of the target script tag.

    Returns:
        Parsed dictionary if found and valid, otherwise None.
    """
    id_pattern = re.compile(
        r"\sid=([\"'])" + re.escape(script_id) + r"\1", re.IGNORECASE
    )
    for open_match in _SCRIPT_OPEN_RE.finditer(html):
        if not id_pattern.search(open_match.group(0)):
            continue
        close_match = _SCRIPT_CLOSE_RE.search(html, open_match.end())
        if close_match is None:
            return None
        try:
            obj = json.loads(html[open_match.end() : close_match.start()])
        except json.JSONDecodeError:
            return None
        return obj if isinstance(obj, dict) else None
    return None


def _get_yt_text(obj: Any) -> str:
    """Extracts plain text from YouTube simpleText/runs dictionaries.

    Args:
        obj: Arbitrary YouTube text node.

    Returns:
        Extracted string, or empty string if unrecognized.
    """
    if not isinstance(obj, dict):
        return ""
    if "simpleText" in obj:
        return str(obj["simpleText"] or "")
    runs = obj.get("runs")
    if isinstance(runs, list):
        return "".join(
            str(r.get("text") or "") for r in runs if isinstance(r, dict)
        )
    return ""


def _pick_best_thumbnail_url(sources: Any, video_id: str) -> str:
    """Selects the highest-width thumbnail URL, falling back to hqdefault.

    Args:
        sources: List of thumbnail source dicts containing url/width fields.
        video_id: YouTube video identifier used for fallback URL.

    Returns:
        Best available thumbnail image URL string.
    """
    best_url = ""
    best_width = -1
    if isinstance(sources, list):
        for entry in sources:
            if not isinstance(entry, dict):
                continue
            url = entry.get("url")
            if not isinstance(url, str) or not url:
                continue
            raw_width = entry.get("width", 0)
            width = raw_width if isinstance(raw_width, int) else 0
            if width >= best_width:
                best_width = width
                best_url = url
    return best_url or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def _is_lockup_badge_live(tbvm: dict[str, Any]) -> bool:
    """Checks whether a single thumbnailBadgeViewModel indicates LIVE.

    Args:
        tbvm: The thumbnailBadgeViewModel dictionary.

    Returns:
        True if the badge represents an active live stream.
    """
    if tbvm.get("badgeStyle") == LIVE_BADGE_STYLE:
        return True
    for src in _get_list(tbvm, "icon", "sources"):
        if _get_dict(src, "clientResource").get("imageName") == "LIVE":
            return True
    return False


def _is_lockup_badge_upcoming(tbvm: dict[str, Any]) -> bool:
    """Checks whether a non-live thumbnailBadgeViewModel indicates UPCOMING.

    On /streams, completed VODs carry a numeric duration badge (e.g. '1:11:31')
    and an accessibility duration label, whereas upcoming streams carry a
    localized non-duration badge (e.g. 'UPCOMING' / '即將直播') with no icon.

    Args:
        tbvm: The thumbnailBadgeViewModel dictionary.

    Returns:
        True if the badge matches an upcoming stream candidate.
    """
    if _get_list(tbvm, "icon", "sources"):
        return False
    text = str(tbvm.get("text") or "").strip()
    if not text or _DURATION_TEXT_RE.fullmatch(text):
        return False
    has_duration_label = bool(
        _get_dict(tbvm, "rendererContext", "accessibilityContext").get("label")
    )
    return not has_duration_label


def _classify_lockup_event(lvm: dict[str, Any]) -> str:
    """Classifies a lockupViewModel as 'live', 'scheduled', or 'ended'.

    Args:
        lvm: The lockupViewModel dictionary from ytInitialData.

    Returns:
        EventType.LIVE.value, EventType.SCHEDULED.value, or ENDED_STREAM_KEY.
    """
    is_upcoming = False
    overlays = _get_list(lvm, "contentImage", "thumbnailViewModel", "overlays")
    for overlay in overlays:
        for badge in _get_list(
            overlay, "thumbnailBottomOverlayViewModel", "badges"
        ):
            tbvm = _get_dict(badge, "thumbnailBadgeViewModel")
            if _is_lockup_badge_live(tbvm):
                return data.EventType.LIVE.value
            if _is_lockup_badge_upcoming(tbvm):
                is_upcoming = True
    return data.EventType.SCHEDULED.value if is_upcoming else ENDED_STREAM_KEY


def _parse_lockup_stream_item(
    lvm: dict[str, Any], username: str, display_name: str
) -> tuple[str, data.PostDict] | None:
    """Parses a live, scheduled, or ended stream from a lockupViewModel entry.

    Args:
        lvm: The lockupViewModel dictionary.
        username: Normalized YouTube channel handle.
        display_name: Channel display title.

    Returns:
        A (stream_state, PostDict) tuple, or None if contentId is missing.
    """
    video_id = lvm.get("contentId")
    if not isinstance(video_id, str) or not video_id:
        return None
    event_type = _classify_lockup_event(lvm)
    title = _get_dict(lvm, "metadata", "lockupMetadataViewModel", "title").get(
        "content"
    )
    thumb_sources = _get_list(
        lvm, "contentImage", "thumbnailViewModel", "image", "sources"
    )
    thumb_url = _pick_best_thumbnail_url(thumb_sources, video_id)
    post: data.PostDict = {
        "id": video_id,
        "code": video_id,
        "username": username,
        "display_name": display_name,
        "text": str(title or ""),
        "timestamp": 0,
        "url": f"https://youtu.be/{video_id}",
        "media_urls": [thumb_url],
    }
    return event_type, post


def _classify_video_renderer_event(vr: dict[str, Any]) -> str:
    """Classifies a legacy videoRenderer as 'live', 'scheduled', or 'ended'.

    Args:
        vr: The legacy videoRenderer dictionary.

    Returns:
        EventType.LIVE.value, EventType.SCHEDULED.value, or ENDED_STREAM_KEY.
    """
    is_upcoming = bool(_get_dict(vr, "upcomingEventData").get("startTime"))
    for overlay in _get_list(vr, "thumbnailOverlays"):
        style = _get_dict(overlay, "thumbnailOverlayTimeStatusRenderer").get(
            "style"
        )
        if style == "LIVE":
            return data.EventType.LIVE.value
        if style == "UPCOMING":
            is_upcoming = True
    for badge in _get_list(vr, "badges"):
        mbr = _get_dict(badge, "metadataBadgeRenderer")
        if mbr.get("style") == LEGACY_LIVE_BADGE_STYLE:
            return data.EventType.LIVE.value
    return data.EventType.SCHEDULED.value if is_upcoming else ENDED_STREAM_KEY


def _parse_video_renderer_stream_item(
    vr: dict[str, Any], username: str, display_name: str
) -> tuple[str, data.PostDict] | None:
    """Parses a live, scheduled, or ended stream from a legacy videoRenderer.

    Args:
        vr: The legacy videoRenderer dictionary.
        username: Normalized YouTube channel handle.
        display_name: Channel display title.

    Returns:
        A (stream_state, PostDict) tuple, or None if videoId is missing.
    """
    video_id = vr.get("videoId")
    if not isinstance(video_id, str) or not video_id:
        return None
    event_type = _classify_video_renderer_event(vr)
    title = _get_yt_text(vr.get("title"))
    thumb_sources = _get_list(vr, "thumbnail", "thumbnails")
    thumb_url = _pick_best_thumbnail_url(thumb_sources, video_id)
    post: data.PostDict = {
        "id": video_id,
        "code": video_id,
        "username": username,
        "display_name": display_name,
        "text": title,
        "timestamp": 0,
        "url": f"https://youtu.be/{video_id}",
        "media_urls": [thumb_url],
    }
    return event_type, post


def _find_streams_tab(yt_data: dict[str, Any]) -> dict[str, Any] | None:
    """Finds the selected /streams tabRenderer in ytInitialData.

    Verifies that the selected tab's canonical URL ends with '/streams' so
    channels without a Live tab (which silently fall back to '/featured')
    return None.

    Args:
        yt_data: Parsed ytInitialData dictionary.

    Returns:
        The selected streams tabRenderer dict, or None if absent.
    """
    tabs = _get_list(
        yt_data, "contents", "twoColumnBrowseResultsRenderer", "tabs"
    )
    for tab in tabs:
        tr = _get_dict(tab, "tabRenderer")
        if not tr.get("selected"):
            continue
        tab_url = _get_dict(
            tr, "endpoint", "commandMetadata", "webCommandMetadata"
        ).get("url")
        if isinstance(tab_url, str) and tab_url.rstrip("/").endswith(
            "/streams"
        ):
            return tr
        return None
    return None


def extract_youtube_streams_from_html(
    html: str, username: str
) -> dict[str, list[data.PostDict]]:
    """Parses live, scheduled, and ended streams from /@handle/streams HTML.

    Args:
        html: Raw HTML source of the channel's /streams tab.
        username: Normalized YouTube channel handle (without '@').

    Returns:
        Dict with keys 'live', 'scheduled', and 'ended', each mapping to a list
        of PostDict entries.

    Raises:
        YouTubeScrapeError: If ytInitialData is missing from the HTML.
    """
    yt_data = extract_yt_json_object(
        html, "var ytInitialData ="
    ) or _extract_script_json_by_id(html, "yt-initial-data")
    if yt_data is None:
        raise YouTubeScrapeError(
            f"Missing ytInitialData for YouTube channel @{username}."
        )

    channel_meta = _get_dict(yt_data, "metadata", "channelMetadataRenderer")
    raw_title = channel_meta.get("title")
    display_name = (
        raw_title.strip()
        if isinstance(raw_title, str) and raw_title.strip()
        else username
    )

    results: dict[str, list[data.PostDict]] = {
        data.EventType.LIVE.value: [],
        data.EventType.SCHEDULED.value: [],
        ENDED_STREAM_KEY: [],
    }
    streams_tab = _find_streams_tab(yt_data)
    if streams_tab is None:
        return results

    contents = _get_list(streams_tab, "content", "richGridRenderer", "contents")
    seen_by_event: dict[str, set[str]] = {
        data.EventType.LIVE.value: set(),
        data.EventType.SCHEDULED.value: set(),
        ENDED_STREAM_KEY: set(),
    }
    for entry in contents:
        content = _get_dict(entry, "richItemRenderer", "content")
        parsed: tuple[str, data.PostDict] | None = None
        if isinstance(content.get("lockupViewModel"), dict):
            parsed = _parse_lockup_stream_item(
                content["lockupViewModel"], username, display_name
            )
        elif isinstance(content.get("videoRenderer"), dict):
            parsed = _parse_video_renderer_stream_item(
                content["videoRenderer"], username, display_name
            )
        if parsed is not None:
            event_type, post = parsed
            if post["id"] not in seen_by_event[event_type]:
                seen_by_event[event_type].add(post["id"])
                results[event_type].append(post)

    return results


def extract_youtube_live_streams_from_html(
    html: str, username: str
) -> list[data.PostDict]:
    """Parses currently live YouTube streams from /@handle/streams HTML.

    Args:
        html: Raw HTML source of the channel's /streams tab.
        username: Normalized YouTube channel handle (without '@').

    Returns:
        List of PostDict entries for all currently live streams.

    Raises:
        YouTubeScrapeError: If ytInitialData is missing from the HTML.
    """
    return extract_youtube_streams_from_html(html, username)[
        data.EventType.LIVE.value
    ]


def _parse_iso_timestamp(raw: Any) -> int:
    """Converts an ISO-8601 timestamp string into a Unix epoch integer.

    Naive date/datetime strings without timezone offsets are interpreted as UTC
    so timestamps remain deterministic across host timezones.

    Args:
        raw: ISO-8601 datetime string or arbitrary value.

    Returns:
        Positive Unix timestamp integer, or 0 if unparseable or non-positive.
    """
    if not isinstance(raw, str) or not raw.strip():
        return 0
    try:
        parsed = datetime.datetime.fromisoformat(raw.strip())
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    ts = int(parsed.timestamp())
    return ts if ts > 0 else 0


def _parse_unix_timestamp(raw: Any) -> int:
    """Converts a Unix epoch string or integer into a non-negative integer.

    Args:
        raw: Unix timestamp string, integer, or arbitrary value.

    Returns:
        Positive Unix timestamp integer, or 0 if invalid or non-positive.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        return 0
    try:
        val = int(raw)
    except ValueError:
        return 0
    return val if val > 0 else 0


def _extract_watch_timestamp(
    playability: dict[str, Any],
    mf: dict[str, Any],
    *,
    require_upcoming: bool,
) -> int:
    """Extracts the stream or video timestamp from watch-page metadata.

    Prefers liveBroadcastDetails.startTimestamp, falling back to
    offlineSlate.scheduledStartTime, and finally publishDate when
    require_upcoming is False.

    Args:
        playability: The playabilityStatus dictionary.
        mf: The playerMicroformatRenderer dictionary.
        require_upcoming: When True, ignores publishDate.

    Returns:
        Positive Unix timestamp integer, or 0 if unavailable.
    """
    lbd = _get_dict(mf, "liveBroadcastDetails")
    slate = _get_dict(
        playability,
        "liveStreamability",
        "liveStreamabilityRenderer",
        "offlineSlate",
        "liveStreamOfflineSlateRenderer",
    )
    timestamp = _parse_iso_timestamp(
        lbd.get("startTimestamp")
    ) or _parse_unix_timestamp(slate.get("scheduledStartTime"))
    if timestamp > 0 or require_upcoming:
        return timestamp
    return _parse_iso_timestamp(mf.get("publishDate"))


def _extract_handle_from_profile_url(profile_url: Any) -> str:
    """Extracts a lowercased YouTube handle from an ownerProfileUrl string.

    Args:
        profile_url: Channel URL such as 'http://www.youtube.com/@LofiGirl'.

    Returns:
        Normalized handle without '@', or empty string if unavailable.
    """
    if not isinstance(profile_url, str) or not profile_url.strip():
        return ""
    try:
        parsed = parse.urlparse(profile_url)
    except ValueError:
        return ""
    segments = [seg for seg in parsed.path.split("/") if seg]
    if segments and segments[0].startswith("@"):
        return segments[0].lstrip("@").lower()
    return ""


def _parse_watch_player_response(
    html: str, *, require_upcoming: bool = False
) -> data.PostDict | None:
    """Extracts a PostDict from watch page ytInitialPlayerResponse HTML.

    Args:
        html: Raw HTML source of https://www.youtube.com/watch?v=<id>.
        require_upcoming: When True, returns None unless videoDetails marks
            the stream as upcoming (not yet live) with a valid scheduled start
            timestamp.

    Returns:
        A PostDict representing the video/stream, or None if unavailable or
        not matching require_upcoming.
    """
    player = extract_yt_json_object(
        html, "var ytInitialPlayerResponse ="
    ) or _extract_script_json_by_id(html, "yt-initial-player-response")
    if player is None:
        return None

    playability = _get_dict(player, "playabilityStatus")
    if playability.get("status") == "ERROR":
        return None

    vd = _get_dict(player, "videoDetails")
    if not vd.get("videoId"):
        return None
    if require_upcoming and (
        vd.get("isUpcoming") is not True or vd.get("isLive") is True
    ):
        return None

    mf = _get_dict(player, "microformat", "playerMicroformatRenderer")
    timestamp = _extract_watch_timestamp(
        playability, mf, require_upcoming=require_upcoming
    )
    if require_upcoming and timestamp <= 0:
        return None

    resolved_id = str(vd["videoId"])
    username = _extract_handle_from_profile_url(mf.get("ownerProfileUrl"))
    display_name = str(
        vd.get("author") or mf.get("ownerChannelName") or username
    )
    title = str(vd.get("title") or "")
    thumb_sources = _get_list(vd, "thumbnail", "thumbnails")
    thumb_url = _pick_best_thumbnail_url(thumb_sources, resolved_id)

    return {
        "id": resolved_id,
        "code": resolved_id,
        "username": username,
        "display_name": display_name,
        "text": title,
        "timestamp": timestamp,
        "url": f"https://youtu.be/{resolved_id}",
        "media_urls": [thumb_url],
    }


def extract_youtube_post_from_html(html: str) -> data.PostDict | None:
    """Parses a single YouTube video or stream from watch page HTML.

    Args:
        html: Raw HTML source of https://www.youtube.com/watch?v=<id>.

    Returns:
        A PostDict representing the video/stream, or None if unavailable.
    """
    return _parse_watch_player_response(html, require_upcoming=False)


def extract_youtube_upcoming_post_from_html(html: str) -> data.PostDict | None:
    """Parses and confirms an upcoming scheduled stream from watch page HTML.

    Args:
        html: Raw HTML source of https://www.youtube.com/watch?v=<id>.

    Returns:
        A PostDict with exact scheduled timestamp if upcoming, else None.
    """
    return _parse_watch_player_response(html, require_upcoming=True)


async def _fetch_youtube_html(url: str) -> str | None:
    """Fetches a YouTube page over HTTP using aiohttp.

    Args:
        url: The full YouTube URL to request.

    Returns:
        The HTML text on HTTP 200, or None on HTTP 404.

    Raises:
        YouTubeScrapeError: On non-200/404 status codes, timeouts, or network
            errors.
    """
    timeout = aiohttp.ClientTimeout(total=YOUTUBE_TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(
            timeout=timeout, cookies=YOUTUBE_COOKIES
        ) as session:
            async with session.get(
                url, headers=YOUTUBE_REQUEST_HEADERS, allow_redirects=True
            ) as resp:
                if resp.status == 404:
                    return None
                if resp.status != 200:
                    raise YouTubeScrapeError(
                        f"YouTube returned HTTP {resp.status} for {url}"
                    )
                return await resp.text(errors="replace")
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise YouTubeScrapeError(f"Failed to fetch {url}: {exc}") from exc


async def scrape_youtube_streams(
    username: str,
) -> dict[str, list[data.PostDict]]:
    """Scrapes live, scheduled, and ended streams for a YouTube channel handle.

    Args:
        username: YouTube channel handle (with or without leading '@').

    Returns:
        Dict mapping 'live', 'scheduled', and 'ended' to PostDict lists.

    Raises:
        YouTubeScrapeError: On network, timeout, HTTP, or payload parsing
            errors.
    """
    clean_handle = username.strip().lstrip("@").lower()
    url = f"https://www.youtube.com/@{clean_handle}/streams"
    html = await _fetch_youtube_html(url)
    if html is None:
        print(
            f"[YouTube Scraper] Channel @{clean_handle} returned 404, skipping."
        )
        return {
            data.EventType.LIVE.value: [],
            data.EventType.SCHEDULED.value: [],
            ENDED_STREAM_KEY: [],
        }
    return extract_youtube_streams_from_html(html, clean_handle)


async def scrape_youtube_live_streams(username: str) -> list[data.PostDict]:
    """Scrapes currently live streams for a YouTube channel handle.

    Args:
        username: YouTube channel handle (with or without leading '@').

    Returns:
        List of PostDict entries for currently active live streams.

    Raises:
        YouTubeScrapeError: On network, timeout, HTTP, or payload parsing
            errors.
    """
    return (await scrape_youtube_streams(username))[data.EventType.LIVE.value]


async def scrape_youtube_post_by_id(video_id: str) -> data.PostDict | None:
    """Scrapes metadata for a single YouTube video or stream by its video ID.

    Args:
        video_id: YouTube video identifier (e.g. '4t4AQ15yj1M').

    Returns:
        The scraped PostDict, or None if the video was not found.

    Raises:
        YouTubeScrapeError: On network, timeout, or non-200/404 HTTP errors.
    """
    clean_id = video_id.strip()
    url = f"https://www.youtube.com/watch?v={clean_id}"
    html = await _fetch_youtube_html(url)
    if html is None:
        return None
    return extract_youtube_post_from_html(html)


async def scrape_youtube_upcoming_post_by_id(
    video_id: str,
) -> data.PostDict | None:
    """Confirms an upcoming YouTube stream and extracts its scheduled time.

    Args:
        video_id: YouTube video identifier (e.g. '1hEmuJOxNTI').

    Returns:
        Enriched PostDict with startTimestamp if upcoming, else None.

    Raises:
        YouTubeScrapeError: On network, timeout, or non-200/404 HTTP errors.
    """
    clean_id = video_id.strip()
    url = f"https://www.youtube.com/watch?v={clean_id}"
    html = await _fetch_youtube_html(url)
    if html is None:
        return None
    return extract_youtube_upcoming_post_from_html(html)


def _merge_enriched_post(
    base: data.PostDict, enriched: data.PostDict
) -> data.PostDict:
    """Merges watch-page metadata onto a /streams candidate PostDict.

    Args:
        base: Candidate PostDict parsed from /@handle/streams.
        enriched: Detailed PostDict parsed from /watch?v=<id>.

    Returns:
        Combined PostDict preserving non-empty fields.
    """
    return {
        **base,
        "text": enriched["text"] or base["text"],
        "timestamp": enriched["timestamp"] or base["timestamp"],
        "display_name": enriched["display_name"] or base["display_name"],
        "media_urls": enriched["media_urls"] or base["media_urls"],
    }


async def enrich_youtube_post(post: data.PostDict) -> data.PostDict:
    """Enriches a /streams PostDict with watch-page metadata best-effort.

    Falls back to the base PostDict if the watch page is unavailable or raises
    YouTubeScrapeError, so live and VOD notifications are never blocked.

    Args:
        post: Candidate PostDict parsed from /@handle/streams.

    Returns:
        Enriched PostDict with start/publish timestamp and max-res thumbnail
        when available, otherwise the original PostDict.
    """
    try:
        detailed = await scrape_youtube_post_by_id(post["code"])
    except YouTubeScrapeError as exc:
        print(
            "[YouTube Scraper] Watch enrichment skipped for "
            f"{post['code']}: {exc}"
        )
        return post
    if detailed is None:
        return post
    return _merge_enriched_post(post, detailed)


async def scrape_youtube_test_stream(
    username: str, event_type: str = data.EventType.LIVE.value
) -> data.PostDict | None:
    """Fetches a YouTube stream for /test, falling back to latest ended VOD.

    Args:
        username: Normalized YouTube channel handle.
        event_type: Target subscription event type ('live' or 'scheduled').

    Returns:
        Matching active/scheduled stream, latest ended VOD fallback, or None.

    Raises:
        YouTubeScrapeError: On network, timeout, HTTP, or payload parsing
            errors.
    """
    streams = await scrape_youtube_streams(username)
    if event_type == data.EventType.SCHEDULED:
        for cand in streams[data.EventType.SCHEDULED.value]:
            verified = await scrape_youtube_upcoming_post_by_id(cand["code"])
            if verified is not None:
                return _merge_enriched_post(cand, verified)
    elif streams[data.EventType.LIVE.value]:
        return await enrich_youtube_post(streams[data.EventType.LIVE.value][0])

    ended = streams.get(ENDED_STREAM_KEY) or []
    if not ended:
        return None
    return await enrich_youtube_post(ended[0])
