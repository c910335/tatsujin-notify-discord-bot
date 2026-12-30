"""Unit tests for Playwright browser proxy manager."""

# pylint: disable=protected-access

import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock

from playwright import async_api

import browser
import scraper


class BrowserTest(unittest.IsolatedAsyncioTestCase):
    """Test cases for the Browser manager in browser.py."""

    def setUp(self) -> None:
        """Creates an isolated temporary directory for storage state tests."""
        self.test_dir = self.enterContext(
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.state_path = os.path.join(self.test_dir, "browser_state.json")

    async def test_start_stop(self) -> None:
        """Verifies start() and close() manage playwright instances."""
        mock_playwright = mock.MagicMock()
        mock_browser = mock.MagicMock()
        mock_browser.is_connected.return_value = True

        mock_playwright.chromium = mock.MagicMock()
        mock_playwright.chromium.launch = mock.AsyncMock(
            return_value=mock_browser
        )
        mock_browser.close = mock.AsyncMock()
        mock_playwright.stop = mock.AsyncMock()

        async_pw_mock = mock.MagicMock()
        async_pw_mock.start = mock.AsyncMock(return_value=mock_playwright)

        mgr = browser.Browser(storage_state_path=self.state_path)
        with mock.patch(
            "browser.async_api.async_playwright", return_value=async_pw_mock
        ):
            # 1. Start browser
            await mgr.start()
            self.assertIsNotNone(mgr._raw_browser)
            self.assertIsNotNone(mgr._playwright)
            mock_playwright.chromium.launch.assert_called_once()
            async_pw_mock.start.assert_called_once()

            # Starting again should be a no-op
            await mgr.start()
            self.assertEqual(mock_playwright.chromium.launch.call_count, 1)

            # 2. Stop browser
            await mgr.close()
            self.assertIsNone(mgr._raw_browser)
            self.assertIsNone(mgr._playwright)
            mock_browser.close.assert_called_once()
            mock_playwright.stop.assert_called_once()

            # Stopping again should be a no-op
            await mgr.close()
            self.assertEqual(mock_browser.close.call_count, 1)

    async def test_start_cleans_up_playwright_on_launch_failure(self) -> None:
        """Verifies start() stops Playwright if chromium.launch raises."""
        mock_playwright = mock.MagicMock()
        mock_playwright.chromium.launch = mock.AsyncMock(
            side_effect=async_api.Error("launch failed")
        )
        mock_playwright.stop = mock.AsyncMock()

        async_pw_mock = mock.MagicMock()
        async_pw_mock.start = mock.AsyncMock(return_value=mock_playwright)

        mgr = browser.Browser(storage_state_path=self.state_path)
        with mock.patch(
            "browser.async_api.async_playwright", return_value=async_pw_mock
        ):
            with self.assertRaises(async_api.Error):
                await mgr.start()

        mock_playwright.stop.assert_called_once()
        self.assertIsNone(mgr._playwright)
        self.assertIsNone(mgr._raw_browser)

    async def test_close_stops_playwright_when_browser_close_fails(
        self,
    ) -> None:
        """Verifies close() stops Playwright without masking original error."""
        mock_browser = mock.MagicMock()
        mock_browser.close = mock.AsyncMock(
            side_effect=async_api.Error("close failed")
        )
        mock_playwright = mock.MagicMock()
        mock_playwright.stop = mock.AsyncMock(
            side_effect=OSError("stop also failed")
        )

        mgr = browser.Browser(storage_state_path=self.state_path)
        mgr._raw_browser = mock_browser
        mgr._playwright = mock_playwright

        with self.assertRaisesRegex(async_api.Error, "close failed"):
            await mgr.close()

        mock_playwright.stop.assert_called_once()
        self.assertIsNone(mgr._raw_browser)
        self.assertIsNone(mgr._playwright)

    async def test_new_context_default_and_disconnected_recovery(self) -> None:
        """Verifies new_context starts and recovers disconnected browsers."""
        mock_playwright = mock.MagicMock()
        mock_browser = mock.MagicMock()
        mock_browser.is_connected.return_value = True
        mock_context = mock.MagicMock()
        mock_context.add_init_script = mock.AsyncMock()
        mock_context.new_page = mock.AsyncMock()

        mock_playwright.chromium = mock.MagicMock()
        mock_playwright.chromium.launch = mock.AsyncMock(
            return_value=mock_browser
        )
        mock_playwright.stop = mock.AsyncMock()
        mock_browser.new_context = mock.AsyncMock(return_value=mock_context)
        mock_browser.close = mock.AsyncMock()

        async_pw_mock = mock.MagicMock()
        async_pw_mock.start = mock.AsyncMock(return_value=mock_playwright)

        mgr = browser.Browser(storage_state_path=self.state_path)
        with mock.patch(
            "browser.async_api.async_playwright", return_value=async_pw_mock
        ):
            # Missing state file -> no storage_state kwarg passed
            ctx = await mgr.new_context()
            self.assertEqual(ctx, mock_context)
            self.assertNotIn(
                "storage_state", mock_browser.new_context.call_args[1]
            )
            mock_context.add_init_script.assert_called_once_with(
                browser.STEALTH_SCRIPT
            )

            # Simulate browser crash (is_connected -> False)
            mock_browser.is_connected.return_value = False
            await mgr.new_context(storage_state=None)
            self.assertEqual(mock_playwright.chromium.launch.call_count, 2)

        # Fallback when raw browser object lacks is_connected callable
        bare_browser = mock.MagicMock(spec=[])
        mgr._raw_browser = bare_browser
        self.assertTrue(mgr._is_browser_connected())

    async def test_new_context_with_storage_state(self) -> None:
        """Verifies storage state loading when file exists and is valid."""
        mock_browser = mock.MagicMock()
        mock_browser.is_connected.return_value = True
        mock_context = mock.MagicMock()
        mock_context.add_init_script = mock.AsyncMock()
        mock_browser.new_context = mock.AsyncMock(return_value=mock_context)

        with open(self.state_path, "w", encoding="utf-8") as tmp:
            tmp.write('{"cookies": []}')

        mgr = browser.Browser(storage_state_path=self.state_path)
        mgr._raw_browser = mock_browser

        await mgr.new_context()
        call_kwargs = mock_browser.new_context.call_args[1]
        self.assertEqual(call_kwargs.get("storage_state"), self.state_path)

    async def test_new_context_with_invalid_storage_state(self) -> None:
        """Verifies malformed or non-object storage state JSON is ignored."""
        mock_browser = mock.MagicMock()
        mock_browser.is_connected.return_value = True
        mock_context = mock.MagicMock()
        mock_context.add_init_script = mock.AsyncMock()
        mock_browser.new_context = mock.AsyncMock(return_value=mock_context)

        mgr = browser.Browser(storage_state_path=self.state_path)
        mgr._raw_browser = mock_browser

        for bad_payload in (
            "invalid json content",
            "null",
            "[]",
            '{"cookies": "not_a_list"}',
            '{"origins": 123}',
        ):
            mock_browser.new_context.reset_mock()
            with open(self.state_path, "w", encoding="utf-8") as tmp:
                tmp.write(bad_payload)
            await mgr.new_context()
            call_kwargs = mock_browser.new_context.call_args[1]
            self.assertNotIn("storage_state", call_kwargs)

    async def test_save_storage_state(self) -> None:
        """Verifies save_storage_state writes atomically and handles errors."""
        mock_context = mock.MagicMock()
        mock_context.storage_state = mock.AsyncMock(
            return_value={"cookies": [{"name": "a", "value": "1"}]}
        )

        mgr = browser.Browser(storage_state_path=self.state_path)
        await mgr.save_storage_state(mock_context)
        mock_context.storage_state.assert_called_once_with()
        with open(self.state_path, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(saved, {"cookies": [{"name": "a", "value": "1"}]})

        # Playwright error handled gracefully
        mock_context.storage_state = mock.AsyncMock(
            side_effect=async_api.Error("Save failed")
        )
        await mgr.save_storage_state(mock_context)

        # Serialization error cleans up temp file
        initial_files = set(os.listdir(self.test_dir))
        mock_context.storage_state = mock.AsyncMock(return_value=object())
        await mgr.save_storage_state(mock_context)
        self.assertEqual(set(os.listdir(self.test_dir)), initial_files)

        # NamedTemporaryFile failure before temp_path is set
        with mock.patch(
            "tempfile.NamedTemporaryFile", side_effect=OSError("no tmp")
        ):
            mock_context.storage_state = mock.AsyncMock(return_value={})
            await mgr.save_storage_state(mock_context)

    async def test_apply_cdp_stealth_success(self) -> None:
        """Verifies apply_cdp_stealth issues Network.setUserAgentOverride."""
        mock_context = mock.MagicMock()
        mock_cdp = mock.MagicMock()
        mock_cdp.send = mock.AsyncMock()
        mock_context.new_cdp_session = mock.AsyncMock(return_value=mock_cdp)
        mock_page = mock.MagicMock()

        await browser.Browser.apply_cdp_stealth(mock_context, mock_page)

        mock_context.new_cdp_session.assert_called_once_with(mock_page)
        mock_cdp.send.assert_called_once_with(
            "Network.setUserAgentOverride", browser.CDP_UA_OVERRIDE
        )

    async def test_apply_cdp_stealth_graceful_on_error(self) -> None:
        """Verifies apply_cdp_stealth handles exceptions without crashing."""
        # 1. No new_cdp_session attribute
        bare_context = mock.MagicMock(spec=[])
        mock_page = mock.MagicMock()
        await browser.Browser.apply_cdp_stealth(bare_context, mock_page)

        # 2. async_api.Error raised by new_cdp_session
        err_context = mock.MagicMock()
        err_context.new_cdp_session = mock.AsyncMock(
            side_effect=async_api.Error("CDP error")
        )
        await browser.Browser.apply_cdp_stealth(err_context, mock_page)

    async def test_wrapped_new_page_calls_cdp(self) -> None:
        """Verifies context.new_page wrapped by new_context applies CDP."""
        mock_browser = mock.MagicMock()
        mock_browser.is_connected.return_value = True
        mock_context = mock.MagicMock()
        mock_context.add_init_script = mock.AsyncMock()
        mock_cdp = mock.MagicMock()
        mock_cdp.send = mock.AsyncMock()
        mock_context.new_cdp_session = mock.AsyncMock(return_value=mock_cdp)

        mock_page = mock.MagicMock()
        mock_context.new_page = mock.AsyncMock(return_value=mock_page)
        mock_browser.new_context = mock.AsyncMock(return_value=mock_context)

        mgr = browser.Browser(storage_state_path=self.state_path)
        mgr._raw_browser = mock_browser

        ctx = await mgr.new_context()
        page = await ctx.new_page()

        self.assertEqual(page, mock_page)
        mock_cdp.send.assert_called_once_with(
            "Network.setUserAgentOverride", browser.CDP_UA_OVERRIDE
        )

    async def test_browser_new_page_helper(self) -> None:
        """Verifies Browser.new_page creates a page and applies stealth."""
        mgr = browser.Browser(storage_state_path=self.state_path)
        mock_page = mock.MagicMock()

        # Case 1: context.new_page already wrapped as _stealth_new_page
        mock_context_wrapped = mock.MagicMock()

        async def _stealth_new_page() -> async_api.Page:
            return mock_page

        mock_context_wrapped.new_page = _stealth_new_page
        with mock.patch.object(
            browser.Browser, "apply_cdp_stealth", new_callable=mock.AsyncMock
        ) as mock_stealth:
            res1 = await mgr.new_page(mock_context_wrapped)
            self.assertEqual(res1, mock_page)
            mock_stealth.assert_not_called()

        # Case 2: context.new_page is raw mock
        mock_context_raw = mock.MagicMock()
        mock_context_raw.new_page = mock.AsyncMock(return_value=mock_page)
        with mock.patch.object(
            browser.Browser, "apply_cdp_stealth", new_callable=mock.AsyncMock
        ) as mock_stealth:
            res2 = await mgr.new_page(mock_context_raw)
            self.assertEqual(res2, mock_page)
            mock_stealth.assert_called_once_with(mock_context_raw, mock_page)

    async def test_open_page_serializes_and_releases_page_lock(self) -> None:
        """Verifies open_page serializes via page_lock and releases on error."""
        mgr = browser.Browser(storage_state_path=self.state_path)
        events: list[str] = []
        entered_first = asyncio.Event()
        release_first = asyncio.Event()

        mock_page = mock.MagicMock()
        mock_page.goto = mock.AsyncMock(return_value=mock.MagicMock(status=200))
        mock_page.close = mock.AsyncMock()
        mock_ctx = mock.MagicMock()
        mock_ctx.__aenter__ = mock.AsyncMock(return_value=mock_ctx)
        mock_ctx.__aexit__ = mock.AsyncMock(return_value=None)
        mock_ctx.new_page = mock.AsyncMock(return_value=mock_page)
        mock_ctx.storage_state = mock.AsyncMock(return_value={})
        mgr.new_context = mock.AsyncMock(return_value=mock_ctx)

        async def _use_page(label: str, hold: bool = False) -> None:
            async with scraper.open_page(mgr, f"https://example.com/{label}"):
                events.append(f"enter:{label}")
                if hold:
                    entered_first.set()
                    await release_first.wait()
                events.append(f"exit:{label}")

        t1 = asyncio.create_task(_use_page("loop", hold=True))
        await entered_first.wait()
        t2 = asyncio.create_task(_use_page("slash_cmd"))
        await asyncio.sleep(0)
        self.assertTrue(mgr.page_lock.locked())
        self.assertNotIn("enter:slash_cmd", events)
        release_first.set()
        await asyncio.gather(t1, t2)
        self.assertFalse(mgr.page_lock.locked())
        self.assertLess(
            events.index("exit:loop"), events.index("enter:slash_cmd")
        )

        # HTTP 429 error is not masked if page.close() raises OSError AND
        # context.__aexit__ raises async_api.Error (context still closes!)
        mock_page.goto = mock.AsyncMock(return_value=mock.MagicMock(status=429))
        mock_page.close = mock.AsyncMock(side_effect=OSError("Pipe broken"))
        mock_ctx.__aexit__ = mock.AsyncMock(
            side_effect=async_api.Error("Target closed")
        )
        with self.assertRaises(scraper.RateLimitError):
            async with scraper.open_page(mgr, "https://example.com/429"):
                self.fail("Expected RateLimitError")
        mock_ctx.__aexit__.assert_awaited_once()
        self.assertFalse(mgr.page_lock.locked())

        # new_page failure skips page.close() and still exits context cleanly
        mock_ctx.__aexit__ = mock.AsyncMock(return_value=None)
        mock_ctx.new_page = mock.AsyncMock(
            side_effect=async_api.Error("new_page failed")
        )
        mock_page.close.reset_mock()
        with self.assertRaises(async_api.Error):
            async with scraper.open_page(mgr, "https://example.com/fail"):
                self.fail("Expected async_api.Error")
        mock_page.close.assert_not_called()
        mock_ctx.__aexit__.assert_awaited_once()
        self.assertFalse(mgr.page_lock.locked())

    async def test_start_cancel_recovery_and_init_script_cleanup(self) -> None:
        """Verifies cancel cleanup, dead-browser recovery, and ctx close."""
        # 1. CancelledError during chromium.launch() stops Playwright
        mock_pw = mock.MagicMock()
        mock_pw.chromium.launch = mock.AsyncMock(
            side_effect=asyncio.CancelledError()
        )
        mock_pw.stop = mock.AsyncMock()
        pw_ctx = mock.MagicMock(start=mock.AsyncMock(return_value=mock_pw))

        mgr = browser.Browser(storage_state_path=self.state_path)
        with mock.patch(
            "browser.async_api.async_playwright", return_value=pw_ctx
        ):
            with self.assertRaises(asyncio.CancelledError):
                await mgr.start()
        mock_pw.stop.assert_awaited_once()

        # 2. Dead-browser recovery suppresses close()/stop() errors and restarts
        dead_browser = mock.MagicMock()
        dead_browser.is_connected.return_value = False
        dead_browser.close = mock.AsyncMock(
            side_effect=async_api.Error("Target closed")
        )
        dead_pw = mock.MagicMock()
        dead_pw.stop = mock.AsyncMock(side_effect=OSError("Pipe broken"))
        mgr._raw_browser = dead_browser
        mgr._playwright = dead_pw

        fresh_browser = mock.MagicMock()
        fresh_browser.is_connected.return_value = True
        fresh_browser.close = mock.AsyncMock()
        fresh_pw = mock.MagicMock()
        fresh_pw.chromium.launch = mock.AsyncMock(return_value=fresh_browser)
        fresh_pw.stop = mock.AsyncMock()
        pw_ctx2 = mock.MagicMock(start=mock.AsyncMock(return_value=fresh_pw))
        with mock.patch(
            "browser.async_api.async_playwright", return_value=pw_ctx2
        ):
            await mgr.start()
        self.assertIs(mgr._raw_browser, fresh_browser)

        # 3. Failing add_init_script closes newly created context
        bad_ctx = mock.MagicMock()
        bad_ctx.add_init_script = mock.AsyncMock(
            side_effect=async_api.Error("init script failed")
        )
        bad_ctx.close = mock.AsyncMock()
        fresh_browser.new_context = mock.AsyncMock(return_value=bad_ctx)
        with self.assertRaises(async_api.Error):
            await mgr.new_context()
        bad_ctx.close.assert_awaited_once()

    async def test_new_context_concurrent_close_recovery(self) -> None:
        """Verifies new_context recovers cleanly if close() races storage IO."""
        mgr = browser.Browser(storage_state_path=self.state_path)
        initial_browser = mock.MagicMock()
        initial_browser.is_connected.return_value = True
        initial_browser.close = mock.AsyncMock()
        mgr._raw_browser = initial_browser

        ok_ctx = mock.MagicMock(add_init_script=mock.AsyncMock())
        restarted_browser = mock.MagicMock()
        restarted_browser.is_connected.return_value = True
        restarted_browser.new_context = mock.AsyncMock(return_value=ok_ctx)
        restarted_pw = mock.MagicMock(
            chromium=mock.MagicMock(
                launch=mock.AsyncMock(return_value=restarted_browser)
            ),
            stop=mock.AsyncMock(),
        )
        pw_ctx = mock.MagicMock(start=mock.AsyncMock(return_value=restarted_pw))
        orig_to_thread = asyncio.to_thread

        async def _close_during_check(fn: object, *args: object) -> bool:
            await mgr.close()
            return await orig_to_thread(fn, *args)

        with (
            mock.patch(
                "browser.async_api.async_playwright", return_value=pw_ctx
            ),
            mock.patch("asyncio.to_thread", side_effect=_close_during_check),
        ):
            ctx = await mgr.new_context()
        self.assertIs(ctx, ok_ctx)


if __name__ == "__main__":
    unittest.main()
