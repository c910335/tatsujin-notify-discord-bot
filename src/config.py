"""Configuration settings for Tatsujin's Notify Discord Bot."""

import math
import os
import sys

import dotenv

# Load .env file (skip loading during unit tests to ensure isolation)
if "unittest" not in sys.modules:
    dotenv.load_dotenv()


def _get_int_env(name: str, default: int, min_value: int | None = None) -> int:
    """Reads an integer environment variable with fallback and clamping.

    Args:
        name: Environment variable name.
        default: Default integer if unset or blank.
        min_value: Optional inclusive lower bound.

    Returns:
        Parsed and clamped integer value.

    Raises:
        ValueError: If the environment value is not a valid integer.
    """
    raw = os.getenv(name, "").strip()
    value = int(raw) if raw else default
    if min_value is not None:
        return max(min_value, value)
    return value


def _get_float_env(
    name: str, default: float, min_value: float | None = None
) -> float:
    """Reads a float environment variable with fallback and clamping.

    Args:
        name: Environment variable name.
        default: Default float if unset or blank.
        min_value: Optional inclusive lower bound.

    Returns:
        Parsed and clamped float value.

    Raises:
        ValueError: If the environment value is non-numeric or non-finite.
    """
    raw = os.getenv(name, "").strip()
    value = float(raw) if raw else default
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    if min_value is not None:
        return max(min_value, value)
    return value


# Discord Bot Token
DISCORD_TOKEN = os.getenv("TNDB_DISCORD_TOKEN", "YOUR_DISCORD_TOKEN_HERE")

# Discord channel ID to report bot errors to (admin channel)
ADMIN_CHANNEL_ID = _get_int_env("TNDB_ADMIN_CHANNEL_ID", 0, min_value=0)

# How often each platform loop checks for updates (in seconds)
THREADS_HEARTBEAT_DELAY_SECONDS = _get_int_env(
    "TNDB_THREADS_HEARTBEAT_DELAY_SECONDS", 300, min_value=1
)
INSTAGRAM_HEARTBEAT_DELAY_SECONDS = _get_int_env(
    "TNDB_INSTAGRAM_HEARTBEAT_DELAY_SECONDS", 1200, min_value=1
)
YOUTUBE_HEARTBEAT_DELAY_SECONDS = _get_int_env(
    "TNDB_YOUTUBE_HEARTBEAT_DELAY_SECONDS", 120, min_value=1
)

# Maximum random jitter to add/subtract from heartbeat interval (in seconds)
HEARTBEAT_JITTER_SECONDS = _get_float_env(
    "TNDB_HEARTBEAT_JITTER_SECONDS", 30.0, min_value=0.0
)

# Cooldown sleep between checking individual targets (in seconds)
CHECK_DELAY_SECONDS = _get_float_env(
    "TNDB_CHECK_DELAY_SECONDS", 5.0, min_value=0.0
)

# Maximum random jitter to add to check delay (in seconds)
CHECK_JITTER_SECONDS = _get_float_env(
    "TNDB_CHECK_JITTER_SECONDS", 2.5, min_value=0.0
)

# Base cooldown duration for exponential backoff on rate limits (in seconds)
RATE_LIMIT_COOLDOWN_SECONDS = _get_int_env(
    "TNDB_RATE_LIMIT_COOLDOWN_SECONDS", 900, min_value=1
)

# Maximum cooldown cap for exponential backoff on rate limits (in seconds)
RATE_LIMIT_MAX_COOLDOWN_SECONDS = _get_int_env(
    "TNDB_RATE_LIMIT_MAX_COOLDOWN_SECONDS", 43200, min_value=1
)

# Predefined message templates offered as autocomplete choices for /subscribe
NOTIFICATION_MESSAGE_TEMPLATES = (
    "{mention} {name} 發布了新貼文： {url}",
    "**{name}** 發文囉！{quoted_text}",
    "**{name}** 發文囉！\n{preview_text}",
    "{mention} **{name}**:\n{text}",
    "{mention} **{name}**:{quoted_preview_text}",
    "{mention} **{name}** 開台囉！{quoted_text}",
    "{mention} **{name}** 正在直播：{text}\n{url}",
    "{mention} **{name}** 預定於 {time} 開台！{quoted_text}",
    "{mention} **{name}** 預告了新直播（{time}）：\n{text}\n{url}",
    "{text}",
)
