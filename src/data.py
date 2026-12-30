"""Data persistence management for subscriptions and seen post cache."""

import contextlib
import enum
import json
import os
import tempfile
import threading
from typing import Any, NotRequired, TypedDict

MAX_SEEN_POSTS_PER_TARGET = 1000


class Platform(enum.StrEnum):
    """Supported social media platforms."""

    THREADS = "threads"
    INSTAGRAM = "instagram"
    YOUTUBE = "youtube"


class EventType(enum.StrEnum):
    """Supported notification event types for YouTube subscriptions."""

    LIVE = "live"
    SCHEDULED = "scheduled"


def normalize_event_type(
    platform: str | Platform,
    event_type: str | EventType | None = None,
) -> str:
    """Normalizes an event type for a given platform.

    YouTube subscriptions default to EventType.LIVE and accept LIVE or
    SCHEDULED. Single-event platforms (Threads, Instagram) return "".

    Args:
        platform: The social platform string or enum.
        event_type: Optional event type string or enum.

    Returns:
        Normalized event type string ("live", "scheduled", or "").
    """
    if str(platform).strip().lower() != Platform.YOUTUBE:
        return ""
    cleaned = str(event_type or "").strip().lower()
    if cleaned in {EventType.LIVE.value, EventType.SCHEDULED.value}:
        return cleaned
    return EventType.LIVE.value


class SubscriptionDict(TypedDict):
    """Specific schema for a Discord channel subscription to a user."""

    username: str
    channel_id: int
    server_id: int | None
    message: str
    mention: str
    include_media: bool
    platform: str
    event_type: NotRequired[str]


class PostDict(TypedDict):
    """Specific schema for a parsed social media post."""

    id: str
    code: str
    username: str
    display_name: str
    text: str
    timestamp: int
    url: str | None
    media_urls: list[str]


def atomic_write_json(filepath: str, payload: Any) -> None:
    """Atomically writes a JSON payload to disk via temp file + os.replace.

    Args:
        filepath: The destination file path.
        payload: The JSON-serializable data to write.

    Raises:
        OSError: If temporary directory is unwritable or replacement fails.
        TypeError: If payload is not JSON serializable.
        ValueError: If JSON encoding fails.
    """
    dir_name = os.path.dirname(os.path.abspath(filepath))
    temp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", dir=dir_name, delete=False, encoding="utf-8"
        ) as tf:
            temp_path = tf.name
            json.dump(payload, tf, indent=2, ensure_ascii=False)
            tf.flush()
            os.fsync(tf.fileno())
        os.replace(temp_path, filepath)
    except BaseException:
        if temp_path:
            with contextlib.suppress(OSError):
                os.remove(temp_path)
        raise


def _validate_subscription_item(item: Any) -> SubscriptionDict | None:
    """Validates and normalizes a raw subscription dictionary from JSON.

    Args:
        item: Arbitrary JSON element loaded from the subscriptions file.

    Returns:
        A normalized SubscriptionDict if mandatory fields are valid, else None.
    """
    if not isinstance(item, dict):
        return None
    raw_user = item.get("username")
    channel_id = item.get("channel_id")
    message = item.get("message")
    if (
        not isinstance(raw_user, str)
        or not raw_user.strip()
        or isinstance(channel_id, bool)
        or not isinstance(channel_id, int)
        or not isinstance(message, str)
    ):
        return None

    raw_server = item.get("server_id")
    server_id = (
        raw_server
        if isinstance(raw_server, int) and not isinstance(raw_server, bool)
        else None
    )
    raw_platform = item.get("platform")
    platform = (
        str(raw_platform).strip().lower()
        if raw_platform is not None and str(raw_platform).strip()
        else Platform.THREADS.value
    )
    raw_mention = item.get("mention")
    mention = raw_mention if isinstance(raw_mention, str) else ""
    return {
        "username": raw_user.strip().lower(),
        "channel_id": channel_id,
        "server_id": server_id,
        "message": message,
        "mention": mention,
        "include_media": bool(item.get("include_media", False)),
        "platform": platform,
        "event_type": normalize_event_type(platform, item.get("event_type")),
    }


def _normalize_cache_key(raw_key: str) -> str:
    """Normalizes a cache key, migrating bare legacy keys to threads:.

    Args:
        raw_key: Raw dictionary key loaded from disk.

    Returns:
        Normalized cache key string.
    """
    cleaned = raw_key.strip().lower()
    if ":" in cleaned:
        return ":".join(part.strip() for part in cleaned.split(":"))
    return f"{Platform.THREADS.value}:{cleaned}"


class DataStore:
    """Thread-safe file persistence manager for subscriptions and seen posts."""

    DATA_FILE = "data.json"
    SEEN_FILE = "seen_posts.json"
    DISPLAY_NAMES_FILE = "display_names.json"

    def __init__(self) -> None:
        """Initializes the locks and internal storage caches."""
        self.lock = threading.RLock()
        self.subscriptions: list[SubscriptionDict] = []
        self.seen_posts: dict[str, list[str]] = {}
        # Cache of platform:username -> display_name from last scrape
        self.display_names: dict[str, str] = {}
        self.load()

    def _load_subscriptions_file(self) -> list[SubscriptionDict]:
        """Loads and validates subscriptions from DATA_FILE.

        Returns:
            Validated list of SubscriptionDict entries.
        """
        if not os.path.exists(self.DATA_FILE):
            return []
        try:
            with open(self.DATA_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, list):
                raise ValueError("Subscriptions file must contain a JSON list.")
            validated: list[SubscriptionDict] = []
            for item in raw:
                sub = _validate_subscription_item(item)
                if sub is not None:
                    validated.append(sub)
            return validated
        except (json.JSONDecodeError, OSError, TypeError, ValueError) as e:
            print(f"Error loading subscriptions: {e}")
            return []

    def _load_seen_posts_file(self) -> dict[str, list[str]]:
        """Loads, validates, and migrates seen posts from SEEN_FILE.

        Returns:
            Normalized mapping of cache keys to seen post ID lists.
        """
        if not os.path.exists(self.SEEN_FILE):
            return {}
        try:
            with open(self.SEEN_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("Seen posts file must contain a JSON object.")
            normalized: dict[str, list[str]] = {}
            for key, value in raw.items():
                if not isinstance(key, str) or not isinstance(value, list):
                    continue
                norm_key = _normalize_cache_key(key)
                existing = normalized.setdefault(norm_key, [])
                for post_id in value:
                    pid_str = str(post_id)
                    if pid_str not in existing:
                        existing.append(pid_str)
            return normalized
        except (json.JSONDecodeError, OSError, TypeError, ValueError) as e:
            print(f"Error loading seen posts cache: {e}")
            return {}

    def _load_display_names_file(self) -> dict[str, str]:
        """Loads, validates, and migrates display names from DISPLAY_NAMES_FILE.

        Returns:
            Normalized mapping of cache keys to display name strings.
        """
        if not os.path.exists(self.DISPLAY_NAMES_FILE):
            return {}
        try:
            with open(self.DISPLAY_NAMES_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError(
                    "Display names file must contain a JSON object."
                )
            normalized: dict[str, str] = {}
            for key, value in raw.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    continue
                norm_key = _normalize_cache_key(key)
                if ":" in key or norm_key not in normalized:
                    normalized[norm_key] = value
            return normalized
        except (json.JSONDecodeError, OSError, TypeError, ValueError) as e:
            print(f"Error loading display names cache: {e}")
            return {}

    def load(self) -> None:
        """Loads subscriptions and seen posts cache from disk."""
        with self.lock:
            self.subscriptions = self._load_subscriptions_file()
            self.seen_posts = self._load_seen_posts_file()
            self.display_names = self._load_display_names_file()

    def _safe_write(self, filepath: str, data: Any) -> None:
        """Atomically writes data to a file via a temporary file.

        Args:
            filepath: The destination file path.
            data: The JSON serializable data to write.

        Raises:
            OSError: If temporary directory is unwritable or replacement fails.
            TypeError: If data is not JSON serializable.
            ValueError: If JSON encoding fails.
        """
        atomic_write_json(filepath, data)

    def save_subscriptions(self) -> None:
        """Saves current subscriptions to data.json."""
        with self.lock:
            try:
                self._safe_write(self.DATA_FILE, self.subscriptions)
                print("Subscriptions data saved.")
            except (OSError, TypeError, ValueError) as e:
                print(f"Failed to save subscriptions: {e}")

    def save_seen_posts(self) -> None:
        """Saves current seen posts cache to seen_posts.json."""
        with self.lock:
            try:
                self._safe_write(self.SEEN_FILE, self.seen_posts)
                print("Seen posts data saved.")
            except (OSError, TypeError, ValueError) as e:
                print(f"Failed to save seen posts: {e}")

    def save_display_names(self) -> None:
        """Saves current display names cache to display_names.json."""
        with self.lock:
            try:
                self._safe_write(self.DISPLAY_NAMES_FILE, self.display_names)
                print("Display names data saved.")
            except (OSError, TypeError, ValueError) as e:
                print(f"Failed to save display names: {e}")

    def _get_cache_key(
        self, username: str, platform: str | Platform = Platform.THREADS
    ) -> str:
        """Computes the internal cache key for display names.

        Args:
            username: The profile username.
            platform: The platform name.

        Returns:
            The normalized cache key string in '{platform}:{username}' format.
        """
        username_clean = username.strip().lower()
        platform_clean = str(platform).strip().lower()
        return f"{platform_clean}:{username_clean}"

    def _get_seen_cache_key(
        self,
        username: str,
        platform: str | Platform = Platform.THREADS,
        event_type: str | EventType | None = None,
    ) -> str:
        """Computes the internal cache key for seen posts.

        Includes the normalized event type for multi-event platforms (YouTube)
        so live and scheduled streams maintain independent baselines.

        Args:
            username: The profile username.
            platform: The platform name.
            event_type: Optional event type for YouTube targets.

        Returns:
            Normalized seen-posts cache key string.
        """
        username_clean = username.strip().lower()
        platform_clean = str(platform).strip().lower()
        norm_event = normalize_event_type(platform_clean, event_type)
        if norm_event:
            return f"{platform_clean}:{norm_event}:{username_clean}"
        return f"{platform_clean}:{username_clean}"

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def add_subscription(
        self,
        username: str,
        channel_id: int,
        server_id: int | None,
        message: str,
        mention: str,
        overwrite: bool,
        include_media: bool = False,
        platform: str | Platform = Platform.THREADS,
        event_type: str | EventType | None = None,
    ) -> bool:
        """Adds or updates a channel subscription to a user.

        Args:
            username: The profile username.
            channel_id: The Discord channel ID.
            server_id: The Discord guild ID, or None for DMs.
            message: The notification template message.
            mention: The mention role or user string.
            overwrite: Whether to overwrite existing subscription settings.
            include_media: Whether to include images/videos in notifications.
            platform: Social platform (Platform.THREADS, Platform.INSTAGRAM,
                or Platform.YOUTUBE).
            event_type: Optional YouTube event type ("live" or "scheduled").

        Returns:
            True if the subscription was successfully created or updated,
            False otherwise.
        """
        username = username.strip().lower()
        platform_str = str(platform).strip().lower()
        norm_event = normalize_event_type(platform_str, event_type)

        with self.lock:
            # Check if already subscribed for this platform & event type
            existing = None
            for sub in self.subscriptions:
                if (
                    sub["platform"] == platform_str
                    and sub["username"] == username
                    and sub["channel_id"] == channel_id
                    and sub.get("event_type", "") == norm_event
                ):
                    existing = sub
                    break

            if existing:
                if not overwrite:
                    return False
                # Update existing
                existing["message"] = message
                existing["mention"] = mention
                existing["server_id"] = server_id
                existing["include_media"] = include_media
                existing["platform"] = platform_str
                existing["event_type"] = norm_event
            else:
                # Create new
                self.subscriptions.append(
                    {
                        "username": username,
                        "channel_id": channel_id,
                        "server_id": server_id,
                        "message": message,
                        "mention": mention,
                        "include_media": include_media,
                        "platform": platform_str,
                        "event_type": norm_event,
                    }
                )

            self.save_subscriptions()
            return True

    def _prune_unused_metadata(
        self, username: str, platforms: list[str]
    ) -> None:
        """Removes orphaned seen_posts and display_names cache entries.

        Caller must hold self.lock.

        Args:
            username: Normalized lowercase username.
            platforms: List of platform strings to inspect.
        """
        seen_dirty = False
        names_dirty = False
        for plat in platforms:
            event_types = (
                [EventType.LIVE.value, EventType.SCHEDULED.value]
                if plat == Platform.YOUTUBE
                else [""]
            )
            for ev in event_types:
                has_ev_sub = any(
                    s["username"] == username
                    and s["platform"] == plat
                    and s.get("event_type", "") == ev
                    for s in self.subscriptions
                )
                if not has_ev_sub:
                    seen_key = self._get_seen_cache_key(
                        username, plat, event_type=ev
                    )
                    if seen_key in self.seen_posts:
                        del self.seen_posts[seen_key]
                        seen_dirty = True

            has_plat_sub = any(
                s["username"] == username and s["platform"] == plat
                for s in self.subscriptions
            )
            if not has_plat_sub:
                name_key = self._get_cache_key(username, plat)
                if name_key in self.display_names:
                    del self.display_names[name_key]
                    names_dirty = True
        if seen_dirty:
            self.save_seen_posts()
        if names_dirty:
            self.save_display_names()

    def remove_subscription(
        self,
        username: str,
        channel_id: int,
        platform: str | None = None,
        event_type: str | EventType | None = None,
    ) -> bool:
        """Removes a channel subscription to a user.

        Args:
            username: The profile username.
            channel_id: The Discord channel ID.
            platform: Optional platform filter. If None, removes matching
                subscription regardless of platform.
            event_type: Optional event type filter ("live" or "scheduled").
                If None, removes matching subscriptions for all event types.

        Returns:
            True if the subscription was successfully removed, False otherwise.
        """
        username = username.strip().lower()
        platform_clean = (
            str(platform).strip().lower() if platform is not None else None
        )
        event_clean = (
            str(event_type).strip().lower() if event_type is not None else None
        )

        with self.lock:
            original_len = len(self.subscriptions)
            self.subscriptions = [
                sub
                for sub in self.subscriptions
                if not (
                    sub["username"] == username
                    and sub["channel_id"] == channel_id
                    and (
                        platform_clean is None
                        or sub["platform"] == platform_clean
                    )
                    and (
                        event_clean is None
                        or sub.get("event_type", "") == event_clean
                    )
                )
            ]

            if len(self.subscriptions) < original_len:
                self.save_subscriptions()
                platforms_to_check = (
                    [p.value for p in Platform]
                    if platform_clean is None
                    else [platform_clean]
                )
                self._prune_unused_metadata(username, platforms_to_check)
                return True
            return False

    def list_subscriptions(self, channel_id: int) -> list[SubscriptionDict]:
        """Lists all subscriptions active for a specific channel ID.

        Args:
            channel_id: The Discord channel ID.

        Returns:
            A list of matching subscription dictionaries (shallow copies).
        """
        with self.lock:
            return [
                sub.copy()
                for sub in self.subscriptions
                if sub["channel_id"] == channel_id
            ]

    def get_unique_targets(self) -> set[tuple[str, str]]:
        """Gets the set of unique (platform, username) pairs subscribed to.

        Returns:
            A set of (platform, lowercase username) tuples.
        """
        with self.lock:
            return {
                (sub["platform"], sub["username"]) for sub in self.subscriptions
            }

    def get_all_sub_usernames(self) -> set[str]:
        """Gets the set of all unique usernames currently subscribed to.

        Returns:
            A set of lowercase username strings.
        """
        with self.lock:
            return {sub["username"] for sub in self.subscriptions}

    def get_subscriptions_for_user(
        self,
        username: str,
        platform: str | None = None,
        event_type: str | EventType | None = None,
    ) -> list[SubscriptionDict]:
        """Gets all subscription objects targeting a specific user.

        Args:
            username: The profile username.
            platform: Optional platform filter.
            event_type: Optional event type filter ("live" or "scheduled").

        Returns:
            A list of matching subscription dictionaries (shallow copies).
        """
        username_clean = username.strip().lower()
        platform_clean = (
            str(platform).strip().lower() if platform is not None else None
        )
        event_clean = (
            str(event_type).strip().lower() if event_type is not None else None
        )
        with self.lock:
            return [
                sub.copy()
                for sub in self.subscriptions
                if sub["username"] == username_clean
                and (
                    platform_clean is None or sub["platform"] == platform_clean
                )
                and (
                    event_clean is None
                    or sub.get("event_type", "") == event_clean
                )
            ]

    # Seen posts helpers
    def has_seen_posts_entry(
        self,
        username: str,
        platform: str | Platform = Platform.THREADS,
        event_type: str | EventType | None = None,
    ) -> bool:
        """Checks if a target user has an entry in seen posts cache.

        Args:
            username: The profile username.
            platform: The platform ("threads", "instagram", or "youtube").
            event_type: Optional event type for YouTube targets.

        Returns:
            True if the target has an initialized seen posts list, False
            otherwise.
        """
        key = self._get_seen_cache_key(
            username, platform, event_type=event_type
        )
        with self.lock:
            return key in self.seen_posts

    def is_post_seen(
        self,
        username: str,
        post_id: str,
        platform: str | Platform = Platform.THREADS,
        event_type: str | EventType | None = None,
    ) -> bool:
        """Checks if a post ID has already been recorded in seen posts cache.

        Args:
            username: The profile username.
            post_id: The post ID to check.
            platform: The platform ("threads", "instagram", or "youtube").
            event_type: Optional event type for YouTube targets.

        Returns:
            True if the post has been processed, False otherwise.
        """
        key = self._get_seen_cache_key(
            username, platform, event_type=event_type
        )
        with self.lock:
            return post_id in self.seen_posts.get(key, [])

    def mark_post_seen(
        self,
        username: str,
        post_id: str,
        platform: str | Platform = Platform.THREADS,
        event_type: str | EventType | None = None,
    ) -> None:
        """Marks a post ID as processed/seen in the cache.

        Trims oldest entries beyond MAX_SEEN_POSTS_PER_TARGET to bound disk
        and memory usage.

        Args:
            username: The profile username.
            post_id: The post ID.
            platform: The platform ("threads", "instagram", or "youtube").
            event_type: Optional event type for YouTube targets.
        """
        with self.lock:
            key = self._get_seen_cache_key(
                username, platform, event_type=event_type
            )
            if key not in self.seen_posts:
                self.seen_posts[key] = []
            if post_id not in self.seen_posts[key]:
                self.seen_posts[key].append(post_id)
                if len(self.seen_posts[key]) > MAX_SEEN_POSTS_PER_TARGET:
                    self.seen_posts[key] = self.seen_posts[key][
                        -MAX_SEEN_POSTS_PER_TARGET:
                    ]
                self.save_seen_posts()

    def init_user_seen_posts(
        self,
        username: str,
        post_ids: list[str],
        platform: str | Platform = Platform.THREADS,
        event_type: str | EventType | None = None,
    ) -> None:
        """Initializes the seen posts cache for a newly added target.

        Args:
            username: The profile username.
            post_ids: The list of pre-existing post IDs.
            platform: The platform ("threads", "instagram", or "youtube").
            event_type: Optional event type for YouTube targets.
        """
        with self.lock:
            key = self._get_seen_cache_key(
                username, platform, event_type=event_type
            )
            if key not in self.seen_posts:
                self.seen_posts[key] = list(post_ids)[
                    -MAX_SEEN_POSTS_PER_TARGET:
                ]
                self.save_seen_posts()

    # Display name cache
    def update_display_name(
        self,
        username: str,
        display_name: str,
        platform: str | Platform = Platform.THREADS,
    ) -> None:
        """Updates the cached display name of a profile.

        Args:
            username: The profile username.
            display_name: The display name text.
            platform: The platform ("threads", "instagram", or "youtube").
        """
        with self.lock:
            key = self._get_cache_key(username, platform)
            if self.display_names.get(key) != display_name:
                self.display_names[key] = display_name
                self.save_display_names()

    def get_display_name(
        self, username: str, platform: str | Platform = Platform.THREADS
    ) -> str:
        """Gets the cached display name or falls back to the username itself.

        Args:
            username: The profile username.
            platform: The platform ("threads", "instagram", or "youtube").

        Returns:
            The cached display name, or the username on cache miss.
        """
        key = self._get_cache_key(username, platform)
        with self.lock:
            return self.display_names.get(key, username)


_db_instance: list[DataStore] = []
_db_lock = threading.Lock()


def get_data_store() -> DataStore:
    """Returns the global DataStore singleton instance (lazily created).

    Returns:
        The thread-safe DataStore singleton instance.
    """
    with _db_lock:
        if not _db_instance:
            _db_instance.append(DataStore())
        return _db_instance[0]
