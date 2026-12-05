"""Data persistence management for subscriptions and seen post cache."""

import enum
import json
import os
import tempfile
import threading
from typing import Any, TypedDict

MAX_SEEN_POSTS_PER_TARGET = 1000


class Platform(enum.StrEnum):
    """Supported social media platforms."""

    THREADS = "threads"
    INSTAGRAM = "instagram"


class SubscriptionDict(TypedDict):
    """Specific schema for a Discord channel subscription to a user."""

    username: str
    channel_id: int
    server_id: int | None
    message: str
    mention: str
    include_media: bool
    platform: str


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
    except Exception:
        if temp_path and os.path.exists(temp_path):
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
    }


def _normalize_cache_key(raw_key: str) -> str:
    """Normalizes a cache key, migrating bare legacy keys to threads:.

    Args:
        raw_key: Raw dictionary key loaded from disk.

    Returns:
        Normalized '{platform}:{username}' cache key.
    """
    cleaned = raw_key.strip().lower()
    if ":" in cleaned:
        platform, username = cleaned.split(":", 1)
        return f"{platform.strip()}:{username.strip()}"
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
        """Computes the internal cache key for seen posts and display names.

        Args:
            username: The profile username.
            platform: The platform name.

        Returns:
            The normalized cache key string in '{platform}:{username}' format.
        """
        username_clean = username.strip().lower()
        platform_clean = str(platform).strip().lower()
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
            platform: Social platform (Platform.THREADS or Platform.INSTAGRAM).

        Returns:
            True if the subscription was successfully created or updated,
            False otherwise.
        """
        username = username.strip().lower()
        platform_str = str(platform).strip().lower()

        with self.lock:
            # Check if already subscribed in this channel for this platform
            existing = None
            for sub in self.subscriptions:
                if (
                    sub["platform"] == platform_str
                    and sub["username"] == username
                    and sub["channel_id"] == channel_id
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
                    }
                )

            self.save_subscriptions()
            return True

    def remove_subscription(
        self,
        username: str,
        channel_id: int,
        platform: str | None = None,
    ) -> bool:
        """Removes a channel subscription to a user.

        Args:
            username: The profile username.
            channel_id: The Discord channel ID.
            platform: Optional platform filter. If None, removes matching
                subscription regardless of platform.

        Returns:
            True if the subscription was successfully removed, False otherwise.
        """
        username = username.strip().lower()
        platform_clean = (
            str(platform).strip().lower() if platform is not None else None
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
                )
            ]

            if len(self.subscriptions) < original_len:
                self.save_subscriptions()

                # Clean up metadata if no channels subscribe to this target
                platforms_to_check = (
                    [Platform.THREADS.value, Platform.INSTAGRAM.value]
                    if platform_clean is None
                    else [platform_clean]
                )
                for p in platforms_to_check:
                    remaining = [
                        s
                        for s in self.subscriptions
                        if s["username"] == username and s["platform"] == p
                    ]
                    if not remaining:
                        key = self._get_cache_key(username, p)
                        if key in self.seen_posts:
                            del self.seen_posts[key]
                            self.save_seen_posts()
                        if key in self.display_names:
                            del self.display_names[key]
                            self.save_display_names()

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
        self, username: str, platform: str | None = None
    ) -> list[SubscriptionDict]:
        """Gets all subscription objects targeting a specific user.

        Args:
            username: The profile username.
            platform: Optional platform filter.

        Returns:
            A list of matching subscription dictionaries (shallow copies).
        """
        username_clean = username.strip().lower()
        platform_clean = (
            str(platform).strip().lower() if platform is not None else None
        )
        with self.lock:
            return [
                sub.copy()
                for sub in self.subscriptions
                if sub["username"] == username_clean
                and (
                    platform_clean is None or sub["platform"] == platform_clean
                )
            ]

    # Seen posts helpers
    def has_seen_posts_entry(
        self, username: str, platform: str | Platform = Platform.THREADS
    ) -> bool:
        """Checks if a target user has an entry in seen posts cache.

        Args:
            username: The profile username.
            platform: The platform ("threads" or "instagram").

        Returns:
            True if the target has an initialized seen posts list, False
            otherwise.
        """
        key = self._get_cache_key(username, platform)
        with self.lock:
            return key in self.seen_posts

    def is_post_seen(
        self,
        username: str,
        post_id: str,
        platform: str | Platform = Platform.THREADS,
    ) -> bool:
        """Checks if a post ID has already been recorded in seen posts cache.

        Args:
            username: The profile username.
            post_id: The post ID to check.
            platform: The platform ("threads" or "instagram").

        Returns:
            True if the post has been processed, False otherwise.
        """
        key = self._get_cache_key(username, platform)
        with self.lock:
            return post_id in self.seen_posts.get(key, [])

    def mark_post_seen(
        self,
        username: str,
        post_id: str,
        platform: str | Platform = Platform.THREADS,
    ) -> None:
        """Marks a post ID as processed/seen in the cache.

        Trims oldest entries beyond MAX_SEEN_POSTS_PER_TARGET to bound disk
        and memory usage.

        Args:
            username: The profile username.
            post_id: The post ID.
            platform: The platform ("threads" or "instagram").
        """
        with self.lock:
            key = self._get_cache_key(username, platform)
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
    ) -> None:
        """Initializes the seen posts cache for a newly added target.

        Args:
            username: The profile username.
            post_ids: The list of pre-existing post IDs.
            platform: The platform ("threads" or "instagram").
        """
        with self.lock:
            key = self._get_cache_key(username, platform)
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
            platform: The platform ("threads" or "instagram").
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
            platform: The platform ("threads" or "instagram").

        Returns:
            The cached display name, or the username on cache miss.
        """
        key = self._get_cache_key(username, platform)
        with self.lock:
            return self.display_names.get(key, username)


_db = DataStore()


def get_data_store() -> DataStore:
    """Returns the global DataStore singleton instance.

    Returns:
        The thread-safe DataStore singleton instance.
    """
    return _db
