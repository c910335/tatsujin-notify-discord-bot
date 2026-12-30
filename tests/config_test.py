"""Unit tests for configuration loading logic."""

# pylint: disable=protected-access

import importlib
import os
import sys
import unittest
from unittest import mock

import config


class ConfigTest(unittest.TestCase):
    """Test cases for the configuration loader in config.py."""

    def setUp(self) -> None:
        """Saves a backup of os.environ."""
        self._environ_backup = dict(os.environ)

    def tearDown(self) -> None:
        """Restores os.environ and reloads config to pristine state."""
        os.environ.clear()
        os.environ.update(self._environ_backup)
        importlib.reload(config)

    def test_load_env_loads_successfully(self) -> None:
        """Verifies that config loads settings via python-dotenv load_dotenv."""

        def mock_load_dotenv() -> bool:
            """Mocks the load_dotenv call to set test variables."""
            os.environ["TNDB_DISCORD_TOKEN"] = "dotenv_token"
            os.environ["TNDB_ADMIN_CHANNEL_ID"] = "987654"
            os.environ["TNDB_THREADS_HEARTBEAT_DELAY_SECONDS"] = "400"
            os.environ["TNDB_INSTAGRAM_HEARTBEAT_DELAY_SECONDS"] = "900"
            os.environ["TNDB_YOUTUBE_HEARTBEAT_DELAY_SECONDS"] = "60"
            os.environ["TNDB_HEARTBEAT_JITTER_SECONDS"] = "45.5"
            os.environ["TNDB_CHECK_JITTER_SECONDS"] = "4.0"
            os.environ["TNDB_RATE_LIMIT_COOLDOWN_SECONDS"] = "600"
            os.environ["TNDB_RATE_LIMIT_MAX_COOLDOWN_SECONDS"] = "86400"
            return True

        with mock.patch("dotenv.load_dotenv", side_effect=mock_load_dotenv):
            with mock.patch.dict(os.environ, {}, clear=True):
                # Remove unittest to simulate non-test environment
                unittest_module = sys.modules.pop("unittest", None)
                try:
                    importlib.reload(config)
                finally:
                    if unittest_module:
                        sys.modules["unittest"] = unittest_module

                self.assertEqual(config.DISCORD_TOKEN, "dotenv_token")
                self.assertEqual(config.ADMIN_CHANNEL_ID, 987654)
                self.assertEqual(config.THREADS_HEARTBEAT_DELAY_SECONDS, 400)
                self.assertEqual(config.INSTAGRAM_HEARTBEAT_DELAY_SECONDS, 900)
                self.assertEqual(config.YOUTUBE_HEARTBEAT_DELAY_SECONDS, 60)
                self.assertEqual(config.HEARTBEAT_JITTER_SECONDS, 45.5)
                self.assertEqual(config.CHECK_JITTER_SECONDS, 4.0)
                self.assertEqual(config.RATE_LIMIT_COOLDOWN_SECONDS, 600)
                self.assertEqual(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS, 86400)

    def test_default_values(self) -> None:
        """Verifies default values when environment variables are not set."""
        with mock.patch.dict(os.environ, {}, clear=True):
            importlib.reload(config)
            self.assertEqual(config.THREADS_HEARTBEAT_DELAY_SECONDS, 300)
            self.assertEqual(config.INSTAGRAM_HEARTBEAT_DELAY_SECONDS, 1200)
            self.assertEqual(config.YOUTUBE_HEARTBEAT_DELAY_SECONDS, 120)
            self.assertEqual(config.RATE_LIMIT_COOLDOWN_SECONDS, 900)
            self.assertEqual(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS, 43200)

    def test_blank_and_clamped_env_values(self) -> None:
        """Verifies blank values fall back and unsafe values are clamped."""
        env = {
            "TNDB_ADMIN_CHANNEL_ID": "   ",
            "TNDB_THREADS_HEARTBEAT_DELAY_SECONDS": "0",
            "TNDB_INSTAGRAM_HEARTBEAT_DELAY_SECONDS": "0",
            "TNDB_YOUTUBE_HEARTBEAT_DELAY_SECONDS": "0",
            "TNDB_HEARTBEAT_JITTER_SECONDS": "-5.0",
            "TNDB_CHECK_DELAY_SECONDS": "-1",
            "TNDB_CHECK_JITTER_SECONDS": "",
            "TNDB_RATE_LIMIT_COOLDOWN_SECONDS": "0",
            "TNDB_RATE_LIMIT_MAX_COOLDOWN_SECONDS": "-10",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            importlib.reload(config)
            self.assertEqual(config.ADMIN_CHANNEL_ID, 0)
            self.assertEqual(config.THREADS_HEARTBEAT_DELAY_SECONDS, 1)
            self.assertEqual(config.INSTAGRAM_HEARTBEAT_DELAY_SECONDS, 1)
            self.assertEqual(config.YOUTUBE_HEARTBEAT_DELAY_SECONDS, 1)
            self.assertEqual(config.HEARTBEAT_JITTER_SECONDS, 0.0)
            self.assertEqual(config.CHECK_DELAY_SECONDS, 0.0)
            self.assertEqual(config.CHECK_JITTER_SECONDS, 2.5)
            self.assertEqual(config.RATE_LIMIT_COOLDOWN_SECONDS, 1)
            self.assertEqual(config.RATE_LIMIT_MAX_COOLDOWN_SECONDS, 1)

    def test_unbounded_env_parsers(self) -> None:
        """Verifies _get_int_env and _get_float_env without min_value."""
        with mock.patch.dict(
            os.environ, {"TEST_INT": "-5", "TEST_FLT": "-2.5"}, clear=False
        ):
            self.assertEqual(config._get_int_env("TEST_INT", 1), -5)
            self.assertEqual(config._get_float_env("TEST_FLT", 1.0), -2.5)

        for non_finite in ("inf", "-inf", "nan"):
            with mock.patch.dict(
                os.environ, {"TEST_BAD_FLT": non_finite}, clear=False
            ):
                with self.assertRaises(ValueError):
                    config._get_float_env("TEST_BAD_FLT", 1.0)


if __name__ == "__main__":
    unittest.main()
