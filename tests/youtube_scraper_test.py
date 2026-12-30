"""Unit tests for the YouTube live stream and video scraper."""

import json
import unittest
from typing import Any
from unittest import mock

import aiohttp

import data
import scraper
from scraper import youtube


def _make_streams_html(
    items: list[dict[str, Any]],
    *,
    tab_url: str = "/@lofigirl/streams",
    selected: bool = True,
    channel_title: Any = "Lofi Girl",
) -> str:
    """Builds minimal YouTube /streams HTML with embedded ytInitialData."""
    tabs: list[dict[str, Any]] = [
        {
            "tabRenderer": {
                "title": "Home",
                "selected": False,
                "endpoint": {
                    "commandMetadata": {
                        "webCommandMetadata": {"url": "/@lofigirl/featured"}
                    }
                },
            }
        },
        {
            "tabRenderer": {
                "title": "Live",
                "selected": selected,
                "endpoint": {
                    "commandMetadata": {"webCommandMetadata": {"url": tab_url}}
                },
                "content": {"richGridRenderer": {"contents": items}},
            }
        },
    ]
    payload: dict[str, Any] = {
        "metadata": {
            "channelMetadataRenderer": (
                {"title": channel_title} if channel_title is not None else {}
            )
        },
        "contents": {"twoColumnBrowseResultsRenderer": {"tabs": tabs}},
    }
    return f"<script>var ytInitialData = {json.dumps(payload)};</script>"


def _make_lockup_item(
    video_id: str,
    title: str,
    *,
    badge: dict[str, Any] | None = None,
    thumbs: list[Any] | None = None,
) -> dict[str, Any]:
    """Builds a richItemRenderer entry containing a lockupViewModel."""
    badge_vm: dict[str, Any] = (
        dict(badge)
        if badge is not None
        else {
            "text": "LIVE",
            "badgeStyle": youtube.LIVE_BADGE_STYLE,
            "icon": {"sources": [{"clientResource": {"imageName": "LIVE"}}]},
        }
    )
    if thumbs is None:
        thumbs = [
            {
                "url": f"https://i.ytimg.com/vi/{video_id}/small.jpg",
                "width": 360,
            },
            {
                "url": f"https://i.ytimg.com/vi/{video_id}/hq720.jpg",
                "width": 720,
            },
        ]
    bottom_overlay = {
        "thumbnailBottomOverlayViewModel": {
            "badges": [
                {"otherBadge": {}},
                {"thumbnailBadgeViewModel": badge_vm},
            ]
        }
    }
    return {
        "richItemRenderer": {
            "content": {
                "lockupViewModel": {
                    "contentId": video_id,
                    "metadata": {
                        "lockupMetadataViewModel": {"title": {"content": title}}
                    },
                    "contentImage": {
                        "thumbnailViewModel": {
                            "image": {"sources": thumbs},
                            "overlays": [{"otherOverlay": {}}, bottom_overlay],
                        }
                    },
                }
            }
        }
    }


def _make_watch_html(player_payload: dict[str, Any]) -> str:
    """Builds minimal YouTube watch page HTML with ytInitialPlayerResponse."""
    return (
        "<script>var ytInitialPlayerResponse = "
        f"{json.dumps(player_payload)};</script>"
    )


def _mock_aiohttp_session(
    status: int = 200,
    text: str = "",
    side_effect: Exception | None = None,
) -> mock.MagicMock:
    """Builds a mock aiohttp.ClientSession async context manager."""
    resp = mock.MagicMock()
    resp.status = status
    resp.text = mock.AsyncMock(return_value=text)
    get_cm = mock.MagicMock()
    if side_effect is not None:
        get_cm.__aenter__ = mock.AsyncMock(side_effect=side_effect)
    else:
        get_cm.__aenter__ = mock.AsyncMock(return_value=resp)
    get_cm.__aexit__ = mock.AsyncMock(return_value=None)

    session = mock.MagicMock()
    session.get.return_value = get_cm

    session_cm = mock.MagicMock()
    session_cm.__aenter__ = mock.AsyncMock(return_value=session)
    session_cm.__aexit__ = mock.AsyncMock(return_value=None)
    return session_cm


class TestYouTubeScraperParsing(unittest.TestCase):
    """Tests for HTML/JSON parsing helpers in scraper.youtube."""

    def test_extract_yt_json_object_cases(self) -> None:
        """Verifies balanced JSON extraction and malformed edge cases."""
        self.assertEqual(
            youtube.extract_yt_json_object(
                'var ytInitialData = {"a": {"b": 1}}; var x = 2;',
                "var ytInitialData =",
            ),
            {"a": {"b": 1}},
        )
        self.assertIsNone(
            youtube.extract_yt_json_object("<html>no marker</html>", "var yt =")
        )
        self.assertIsNone(
            youtube.extract_yt_json_object("var yt = 123;", "var yt =")
        )
        self.assertIsNone(
            youtube.extract_yt_json_object("var yt =   ", "var yt =")
        )
        self.assertIsNone(
            youtube.extract_yt_json_object(
                'var yt = null; var other = {"a": 1};', "var yt ="
            )
        )
        self.assertIsNone(
            youtube.extract_yt_json_object("var yt = {bad json};", "var yt =")
        )
        # Earlier marker occurrence inside <title> is skipped for real JSON
        self.assertEqual(
            youtube.extract_yt_json_object(
                "<title>How to parse var yt = in Python</title>"
                '<script>var yt = {"real": true};</script>',
                "var yt =",
            ),
            {"real": True},
        )

        # Canary <script id="yt-initial-data" type="application/json"> format
        # pylint: disable=protected-access
        canary_tag = (
            '<script data-id="yt-initial-data">not json</script>'
            '<script id="yt-initial-data" type="application/json" nonce="abc">'
            '{"ok": true}</script >'
        )
        self.assertEqual(
            youtube._extract_script_json_by_id(canary_tag, "yt-initial-data"),
            {"ok": True},
        )
        self.assertIsNone(
            youtube._extract_script_json_by_id(
                '<script id="yt-initial-data">{"unclosed": true}',
                "yt-initial-data",
            )
        )
        self.assertIsNone(
            youtube._extract_script_json_by_id(
                '<script id="yt-initial-data\'>{"bad": 1}</script>',
                "yt-initial-data",
            )
        )
        self.assertIsNone(
            youtube._extract_script_json_by_id(
                '<script id="yt-initial-data">{bad}</script>',
                "yt-initial-data",
            )
        )
        self.assertIsNone(
            youtube._extract_script_json_by_id(
                '<script id="yt-initial-data">[1, 2]</script>',
                "yt-initial-data",
            )
        )
        self.assertIsNone(
            youtube._extract_script_json_by_id(
                "<script" + ' id="yt-initial-data"' * 200,
                "yt-initial-data",
            )
        )

    def test_text_and_thumbnail_helpers(self) -> None:
        """Verifies _get_yt_text and _pick_best_thumbnail_url edge cases."""
        # pylint: disable=protected-access
        self.assertEqual(youtube._get_yt_text("not a dict"), "")
        self.assertEqual(youtube._get_yt_text({"simpleText": "Hello"}), "Hello")
        self.assertEqual(youtube._get_yt_text({"simpleText": None}), "")
        self.assertEqual(
            youtube._get_yt_text(
                {"runs": [{"text": "A"}, "skip", {"text": None}, {"text": "B"}]}
            ),
            "AB",
        )
        self.assertEqual(youtube._get_yt_text({"other": 1}), "")

        self.assertEqual(
            youtube._pick_best_thumbnail_url(
                [
                    "bad",
                    {"url": ""},
                    {"url": "https://img/a.jpg", "width": "unknown"},
                    {"url": "https://img/b.jpg", "width": 720},
                    {"url": "https://img/c.jpg", "width": 360},
                ],
                "vid123",
            ),
            "https://img/b.jpg",
        )
        self.assertEqual(
            youtube._pick_best_thumbnail_url(None, "vid123"),
            "https://i.ytimg.com/vi/vid123/hqdefault.jpg",
        )
        self.assertEqual(
            youtube._extract_handle_from_profile_url("http://[bad/@user"), ""
        )

    def test_extract_live_streams_lockup_and_filtering(self) -> None:
        """Verifies live streams extract cleanly and upcoming/VODs skip."""
        null_badge = {"badgeStyle": youtube.LIVE_BADGE_STYLE}
        null_overlay = {
            "thumbnailBottomOverlayViewModel": {
                "badges": [None, {"thumbnailBadgeViewModel": null_badge}]
            }
        }
        null_title_item: dict[str, Any] = {
            "richItemRenderer": {
                "content": {
                    "lockupViewModel": {
                        "contentId": "liveNullTitle",
                        "metadata": {
                            "lockupMetadataViewModel": {
                                "title": {"content": None}
                            }
                        },
                        "contentImage": {
                            "thumbnailViewModel": {
                                "image": None,
                                "overlays": [None, null_overlay],
                            }
                        },
                    }
                }
            }
        }
        items: list[dict[str, Any]] = [
            _make_lockup_item("liveA", "Live Stream A"),
            # Duplicate video ID should be ignored
            _make_lockup_item("liveA", "Live Stream A Dup"),
            # Live via icon name when badgeStyle is default
            _make_lockup_item(
                "liveB",
                "Live Stream B",
                badge={
                    "text": "LIVE",
                    "badgeStyle": "THUMBNAIL_OVERLAY_BADGE_STYLE_DEFAULT",
                    "icon": {
                        "sources": [{"clientResource": {"imageName": "LIVE"}}]
                    },
                },
                thumbs=[],
            ),
            # Live badge but missing contentId
            _make_lockup_item("", "No ID"),
            # Upcoming stream (classified as scheduled, not live)
            _make_lockup_item(
                "up1",
                "Upcoming Stream",
                badge={
                    "text": "即將直播",
                    "badgeStyle": "THUMBNAIL_OVERLAY_BADGE_STYLE_DEFAULT",
                },
            ),
            # Duplicate upcoming stream should be deduplicated
            _make_lockup_item(
                "up1",
                "Upcoming Stream Dup",
                badge={
                    "text": "UPCOMING",
                    "badgeStyle": "THUMBNAIL_OVERLAY_BADGE_STYLE_DEFAULT",
                },
            ),
            # Past VOD with duration text & accessibility label (skipped)
            _make_lockup_item(
                "vod_dur",
                "Past VOD Duration",
                badge={
                    "text": "1:11:31",
                    "badgeStyle": "THUMBNAIL_OVERLAY_BADGE_STYLE_DEFAULT",
                    "rendererContext": {
                        "accessibilityContext": {"label": "1 hour 11 minutes"}
                    },
                },
            ),
            # Non-duration badge with accessibility label (skipped)
            _make_lockup_item(
                "vod_lbl",
                "Badge With A11y Label",
                badge={
                    "text": "REPLAY",
                    "badgeStyle": "THUMBNAIL_OVERLAY_BADGE_STYLE_DEFAULT",
                    "rendererContext": {
                        "accessibilityContext": {"label": "replay"}
                    },
                },
            ),
            # Non-live icon (skipped for both live and scheduled)
            _make_lockup_item(
                "vod1",
                "Past VOD",
                badge={
                    "text": "VOD",
                    "badgeStyle": "THUMBNAIL_OVERLAY_BADGE_STYLE_DEFAULT",
                    "icon": {
                        "sources": [{"clientResource": {"imageName": "CLOCK"}}]
                    },
                },
            ),
            # Non-dict content & unknown renderer key
            {"richItemRenderer": {"content": "bad"}},
            {"richItemRenderer": {"content": {"unknownRenderer": {}}}},
            # Explicit JSON null fields must not crash or emit "None"
            {"richItemRenderer": None},
            {
                "richItemRenderer": {
                    "content": {"lockupViewModel": {"contentImage": None}}
                }
            },
            null_title_item,
        ]
        html = _make_streams_html(items, channel_title="Lofi Girl")
        posts = youtube.extract_youtube_live_streams_from_html(html, "lofigirl")

        self.assertEqual(len(posts), 3)
        self.assertEqual(posts[0]["id"], "liveA")
        self.assertEqual(posts[0]["url"], "https://youtu.be/liveA")
        self.assertEqual(posts[0]["display_name"], "Lofi Girl")
        self.assertEqual(posts[0]["text"], "Live Stream A")
        self.assertEqual(
            posts[0]["media_urls"],
            ["https://i.ytimg.com/vi/liveA/hq720.jpg"],
        )
        self.assertEqual(posts[1]["id"], "liveB")
        self.assertEqual(
            posts[1]["media_urls"],
            ["https://i.ytimg.com/vi/liveB/hqdefault.jpg"],
        )
        self.assertEqual(posts[2]["id"], "liveNullTitle")
        self.assertEqual(posts[2]["text"], "")

        # Also verify canary <script id="yt-initial-data"> end-to-end
        raw_payload = json.loads(
            html.removeprefix("<script>var ytInitialData = ").removesuffix(
                ";</script>"
            )
        )
        canary_html = (
            '<script id="yt-initial-data" type="application/json">'
            f"{json.dumps(raw_payload)}</script>"
        )
        canary_posts = youtube.extract_youtube_live_streams_from_html(
            canary_html, "lofigirl"
        )
        self.assertEqual(
            [p["id"] for p in canary_posts],
            ["liveA", "liveB", "liveNullTitle"],
        )

        # Verify extract_youtube_streams_from_html separates scheduled & ended
        all_streams = youtube.extract_youtube_streams_from_html(
            html, "lofigirl"
        )
        self.assertEqual([p["id"] for p in all_streams["scheduled"]], ["up1"])
        self.assertEqual(
            all_streams["scheduled"][0]["url"], "https://youtu.be/up1"
        )
        self.assertEqual(
            [p["id"] for p in all_streams["ended"]],
            ["vod_dur", "vod_lbl", "vod1"],
        )

    def test_extract_live_streams_legacy_video_renderer(self) -> None:
        """Verifies fallback parsing for legacy videoRenderer entries."""
        items: list[dict[str, Any]] = [
            {
                "richItemRenderer": {
                    "content": {
                        "videoRenderer": {
                            "videoId": "leg1",
                            "title": {"runs": [{"text": "Legacy Live 1"}]},
                            "thumbnail": {
                                "thumbnails": [
                                    {
                                        "url": "https://img/leg1.jpg",
                                        "width": 720,
                                    }
                                ]
                            },
                            "thumbnailOverlays": [
                                {
                                    "thumbnailOverlayTimeStatusRenderer": {
                                        "style": "LIVE"
                                    }
                                }
                            ],
                        }
                    }
                }
            },
            {
                "richItemRenderer": {
                    "content": {
                        "videoRenderer": {
                            "videoId": "leg2",
                            "title": {"simpleText": "Legacy Live 2"},
                            "badges": [
                                {
                                    "metadataBadgeRenderer": {
                                        "style": youtube.LEGACY_LIVE_BADGE_STYLE
                                    }
                                }
                            ],
                        }
                    }
                }
            },
            {
                "richItemRenderer": {
                    "content": {
                        "videoRenderer": {
                            "videoId": "",
                            "badges": [
                                {
                                    "metadataBadgeRenderer": {
                                        "style": youtube.LEGACY_LIVE_BADGE_STYLE
                                    }
                                }
                            ],
                        }
                    }
                }
            },
            {
                "richItemRenderer": {
                    "content": {
                        "videoRenderer": {
                            "videoId": "leg_up1",
                            "title": {"simpleText": "Legacy Upcoming 1"},
                            "upcomingEventData": {"startTime": "1798698600"},
                        }
                    }
                }
            },
            {
                "richItemRenderer": {
                    "content": {
                        "videoRenderer": {
                            "videoId": "leg_up2",
                            "title": {"simpleText": "Legacy Upcoming 2"},
                            "thumbnailOverlays": [
                                {
                                    "thumbnailOverlayTimeStatusRenderer": {
                                        "style": "UPCOMING"
                                    }
                                }
                            ],
                        }
                    }
                }
            },
            {
                "richItemRenderer": {
                    "content": {
                        "videoRenderer": {
                            "videoId": "leg_vod",
                            "title": {"simpleText": "Old VOD"},
                            "thumbnailOverlays": [
                                {
                                    "thumbnailOverlayTimeStatusRenderer": {
                                        "style": "DEFAULT"
                                    }
                                }
                            ],
                            "badges": [
                                {
                                    "metadataBadgeRenderer": {
                                        "style": "BADGE_STYLE_TYPE_SIMPLE"
                                    }
                                }
                            ],
                        }
                    }
                }
            },
        ]
        html = _make_streams_html(items, channel_title=None)
        streams = youtube.extract_youtube_streams_from_html(html, "chan")
        posts = streams["live"]
        sched = streams["scheduled"]

        self.assertEqual([p["id"] for p in posts], ["leg1", "leg2"])
        self.assertEqual([p["id"] for p in sched], ["leg_up1", "leg_up2"])
        self.assertEqual([p["id"] for p in streams["ended"]], ["leg_vod"])
        self.assertEqual(posts[0]["display_name"], "chan")
        self.assertEqual(posts[0]["text"], "Legacy Live 1")
        self.assertEqual(posts[0]["media_urls"], ["https://img/leg1.jpg"])
        self.assertEqual(posts[1]["text"], "Legacy Live 2")
        self.assertEqual(
            posts[1]["media_urls"],
            ["https://i.ytimg.com/vi/leg2/hqdefault.jpg"],
        )

    def test_extract_live_streams_missing_tab_or_data(self) -> None:
        """Verifies fallback tab returns [] and missing JSON raises."""
        with self.assertRaises(youtube.YouTubeScrapeError):
            youtube.extract_youtube_live_streams_from_html(
                "<html>empty</html>", "kurzgesagt"
            )

        # Channel without Live tab falls back to /featured
        featured_html = _make_streams_html(
            [_make_lockup_item("x", "Should ignore")],
            tab_url="/@kurzgesagt/featured",
        )
        self.assertEqual(
            youtube.extract_youtube_live_streams_from_html(
                featured_html, "kurzgesagt"
            ),
            [],
        )

        # No selected tab at all
        unselected_html = _make_streams_html([], selected=False)
        self.assertEqual(
            youtube.extract_youtube_live_streams_from_html(
                unselected_html, "kurzgesagt"
            ),
            [],
        )

    def test_extract_youtube_post_from_html(self) -> None:
        """Verifies single video/stream watch page parsing and edge cases."""
        self.assertIsNone(youtube.extract_youtube_post_from_html("<html>"))
        self.assertIsNone(
            youtube.extract_youtube_post_from_html(
                _make_watch_html({"playabilityStatus": {"status": "ERROR"}})
            )
        )
        self.assertIsNone(
            youtube.extract_youtube_post_from_html(
                _make_watch_html(
                    {
                        "playabilityStatus": {"status": "OK"},
                        "videoDetails": {},
                    }
                )
            )
        )

        live_html = _make_watch_html(
            {
                "playabilityStatus": {"status": "OK"},
                "videoDetails": {
                    "videoId": "4t4AQ15yj1M",
                    "title": "christmas lofi radio",
                    "author": "Lofi Girl",
                    "thumbnail": {
                        "thumbnails": [
                            {"url": "https://img/small.jpg", "width": 168},
                            {"url": "https://img/max.jpg", "width": 1920},
                        ]
                    },
                },
                "microformat": {
                    "playerMicroformatRenderer": {
                        "ownerProfileUrl": "http://www.youtube.com/@LofiGirl",
                        "ownerChannelName": "Lofi Girl",
                        "liveBroadcastDetails": {
                            "isLiveNow": True,
                            "startTimestamp": "2026-11-03T18:00:39+00:00",
                        },
                    }
                },
            }
        )
        post = youtube.extract_youtube_post_from_html(live_html)
        self.assertIsNotNone(post)
        assert post is not None
        self.assertEqual(post["id"], "4t4AQ15yj1M")
        self.assertEqual(post["username"], "lofigirl")
        self.assertEqual(post["display_name"], "Lofi Girl")
        self.assertEqual(post["text"], "christmas lofi radio")
        self.assertEqual(post["url"], "https://youtu.be/4t4AQ15yj1M")
        self.assertEqual(post["media_urls"], ["https://img/max.jpg"])
        self.assertGreater(post["timestamp"], 0)

        # Canary <script id="yt-initial-player-response"> positive path
        canary_player_payload = json.loads(
            live_html.removeprefix(
                "<script>var ytInitialPlayerResponse = "
            ).removesuffix(";</script>")
        )
        canary_watch_html = (
            '<script id="yt-initial-player-response" type="application/json">'
            f"{json.dumps(canary_player_payload)}</script>"
        )
        canary_post = youtube.extract_youtube_post_from_html(canary_watch_html)
        self.assertEqual(canary_post, post)

        # Edge cases: non-dict microformat / lbd, non-@ profile URL, bad date
        edge_html = _make_watch_html(
            {
                "playabilityStatus": {"status": "OK"},
                "videoDetails": {"videoId": "abc123", "title": "Edge"},
                "microformat": {"playerMicroformatRenderer": "invalid"},
            }
        )
        edge_post = youtube.extract_youtube_post_from_html(edge_html)
        assert edge_post is not None
        self.assertEqual(
            (edge_post["username"], edge_post["timestamp"]), ("", 0)
        )

        channel_url = "https://www.youtube.com/channel/UC1"
        bad_date_html = _make_watch_html(
            {
                "playabilityStatus": {"status": "OK"},
                "videoDetails": {"videoId": "abc124", "title": "Bad Date"},
                "microformat": {
                    "playerMicroformatRenderer": {
                        "ownerProfileUrl": channel_url,
                        "liveBroadcastDetails": "not-a-dict",
                        "publishDate": "not-an-iso-date",
                    }
                },
            }
        )
        bad_date_post = youtube.extract_youtube_post_from_html(bad_date_html)
        assert bad_date_post is not None
        self.assertEqual(
            (bad_date_post["username"], bad_date_post["timestamp"]), ("", 0)
        )

    def test_extract_youtube_upcoming_post_from_html(self) -> None:
        """Verifies upcoming stream verification and UTC date parsing."""
        non_upcoming_html = _make_watch_html(
            {
                "playabilityStatus": {"status": "OK"},
                "videoDetails": {"videoId": "v_reg", "title": "Regular"},
            }
        )
        self.assertIsNone(
            youtube.extract_youtube_upcoming_post_from_html(non_upcoming_html)
        )
        already_live_html = _make_watch_html(
            {
                "playabilityStatus": {"status": "OK"},
                "videoDetails": {
                    "videoId": "v_live",
                    "title": "Already Live",
                    "isUpcoming": True,
                    "isLive": True,
                },
            }
        )
        self.assertIsNone(
            youtube.extract_youtube_upcoming_post_from_html(already_live_html)
        )
        upcoming_html = _make_watch_html(
            {
                "playabilityStatus": {"status": "LIVE_STREAM_OFFLINE"},
                "videoDetails": {
                    "videoId": "1hEmuJOxNTI",
                    "title": "Countdown Live",
                    "author": "hololive",
                    "isUpcoming": True,
                },
                "microformat": {
                    "playerMicroformatRenderer": {
                        "ownerProfileUrl": "http://www.youtube.com/@hololive",
                        "liveBroadcastDetails": {
                            "isLiveNow": False,
                            "startTimestamp": "2026-12-31T06:30:00+00:00",
                        },
                    }
                },
            }
        )
        up_post = youtube.extract_youtube_upcoming_post_from_html(upcoming_html)
        self.assertIsNotNone(up_post)
        assert up_post is not None
        self.assertEqual(up_post["id"], "1hEmuJOxNTI")
        self.assertGreater(up_post["timestamp"], 0)

        def _slate(start_time: object) -> dict[str, object]:
            return {
                "status": "LIVE_STREAM_OFFLINE",
                "liveStreamability": {
                    "liveStreamabilityRenderer": {
                        "offlineSlate": {
                            "liveStreamOfflineSlateRenderer": {
                                "scheduledStartTime": start_time
                            }
                        }
                    }
                },
            }

        # Unscheduled waiting room (no startTimestamp / valid slate time)
        # is rejected for scheduled alerts instead of sending empty {time}
        no_start_html = _make_watch_html(
            {
                "playabilityStatus": _slate("not-a-number"),
                "videoDetails": {
                    "videoId": "up_nostart",
                    "title": "Instant Waiting Room",
                    "isUpcoming": True,
                },
                "microformat": {
                    "playerMicroformatRenderer": {
                        "publishDate": "2026-12-31",
                        "liveBroadcastDetails": {"isLiveNow": False},
                    }
                },
            }
        )
        self.assertIsNone(
            youtube.extract_youtube_upcoming_post_from_html(no_start_html)
        )
        # Reject bool/non-positive slate times; accept valid epoch fallback
        # even when liveBroadcastDetails has a pre-epoch sentinel ISO timestamp
        bad_vd = {"videoId": "up_bad", "title": "Bad", "isUpcoming": True}
        for bad_ts in (True, 0, -5):
            bad_html = _make_watch_html(
                {"playabilityStatus": _slate(bad_ts), "videoDetails": bad_vd}
            )
            self.assertIsNone(
                youtube.extract_youtube_upcoming_post_from_html(bad_html)
            )
        slate_html = _make_watch_html(
            {
                "playabilityStatus": _slate("1798698600"),
                "videoDetails": {**bad_vd, "videoId": "up_slate"},
                "microformat": {
                    "playerMicroformatRenderer": {
                        "liveBroadcastDetails": {
                            "startTimestamp": "0001-01-01T00:00:00Z"
                        }
                    }
                },
            }
        )
        slate_post = youtube.extract_youtube_upcoming_post_from_html(slate_html)
        assert slate_post is not None
        self.assertEqual(slate_post["timestamp"], 1798698600)

        # Date-only publishDate on regular /post parses deterministically as UTC
        regular_date_post = youtube.extract_youtube_post_from_html(
            no_start_html
        )
        assert regular_date_post is not None
        self.assertEqual(regular_date_post["timestamp"], 1798675200)


class TestYouTubeScraperAsync(unittest.IsolatedAsyncioTestCase):
    """Async tests for HTTP scraping and scraper package dispatch."""

    async def test_scrape_youtube_live_streams_http_outcomes(self) -> None:
        """Verifies 200, 404, 503, and ClientError handling."""
        html = _make_streams_html([_make_lockup_item("live1", "Stream 1")])

        with mock.patch(
            "aiohttp.ClientSession",
            return_value=_mock_aiohttp_session(status=200, text=html),
        ):
            posts = await youtube.scrape_youtube_live_streams("@LofiGirl")
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["url"], "https://youtu.be/live1")

        with mock.patch(
            "aiohttp.ClientSession",
            return_value=_mock_aiohttp_session(status=404),
        ):
            posts_404 = await youtube.scrape_youtube_live_streams("missing")
        self.assertEqual(posts_404, [])

        for err_session in (
            _mock_aiohttp_session(status=503),
            _mock_aiohttp_session(side_effect=aiohttp.ClientError("network")),
            _mock_aiohttp_session(side_effect=TimeoutError("timed out")),
        ):
            with mock.patch("aiohttp.ClientSession", return_value=err_session):
                with self.assertRaises(youtube.YouTubeScrapeError):
                    await youtube.scrape_youtube_live_streams("lofigirl")

    async def test_scrape_youtube_post_by_id_and_dispatch(self) -> None:
        """Verifies single-post scrape and scraper.__init__ dispatch."""
        watch_html = _make_watch_html(
            {
                "playabilityStatus": {"status": "OK"},
                "videoDetails": {
                    "videoId": "vid999",
                    "title": "Test Stream",
                    "author": "Tester",
                },
            }
        )
        with mock.patch(
            "aiohttp.ClientSession",
            return_value=_mock_aiohttp_session(status=200, text=watch_html),
        ):
            post = await scraper.scrape_post_by_id(
                mock.MagicMock(), "vid999", platform=data.Platform.YOUTUBE
            )
        assert post is not None
        self.assertEqual(post["url"], "https://youtu.be/vid999")

        with mock.patch(
            "aiohttp.ClientSession",
            return_value=_mock_aiohttp_session(status=404),
        ):
            self.assertIsNone(
                await youtube.scrape_youtube_post_by_id("missing")
            )

        upcoming_watch_html = _make_watch_html(
            {
                "playabilityStatus": {"status": "LIVE_STREAM_OFFLINE"},
                "videoDetails": {
                    "videoId": "up999",
                    "title": "Scheduled Stream",
                    "author": "Tester",
                    "isUpcoming": True,
                },
                "microformat": {
                    "playerMicroformatRenderer": {
                        "liveBroadcastDetails": {
                            "isLiveNow": False,
                            "startTimestamp": "2026-12-31T06:30:00+00:00",
                        }
                    }
                },
            }
        )
        with mock.patch(
            "aiohttp.ClientSession",
            return_value=_mock_aiohttp_session(
                status=200, text=upcoming_watch_html
            ),
        ):
            up_res = await youtube.scrape_youtube_upcoming_post_by_id("up999")
        assert up_res is not None
        self.assertEqual(up_res["id"], "up999")
        self.assertGreater(up_res["timestamp"], 0)

        with mock.patch(
            "aiohttp.ClientSession",
            return_value=_mock_aiohttp_session(status=404),
        ):
            self.assertIsNone(
                await youtube.scrape_youtube_upcoming_post_by_id("missing")
            )

        streams_html = _make_streams_html([_make_lockup_item("liveZ", "Z")])
        with mock.patch(
            "aiohttp.ClientSession",
            return_value=_mock_aiohttp_session(status=200, text=streams_html),
        ):
            dispatched = await scraper.scrape_user_posts(
                mock.MagicMock(), "lofigirl", platform=data.Platform.YOUTUBE
            )
        self.assertEqual([p["id"] for p in dispatched], ["liveZ"])

    async def test_scrape_youtube_test_stream_priority_and_merge(self) -> None:
        """Verifies scrape_youtube_test_stream fallback & field merging."""

        def _post(vid: str, text: str = "Base Title") -> data.PostDict:
            return {
                "id": vid,
                "code": vid,
                "username": "chan",
                "display_name": "Base Name",
                "text": text,
                "timestamp": 0,
                "url": f"https://youtu.be/{vid}",
                "media_urls": ["https://img/base.jpg"],
            }

        base_sched, base_ended = _post("sched1"), _post("vod1", "Ended VOD")
        base_live = _post("live1", "Live Title")
        empty_enriched: data.PostDict = {
            **base_ended,
            "display_name": "",
            "text": "",
            "timestamp": 1796600000,
            "media_urls": [],
        }

        # Unverified scheduled falls through to ended[0], preserving base fields
        with mock.patch.multiple(
            youtube,
            scrape_youtube_streams=mock.AsyncMock(
                return_value={
                    "live": [],
                    "scheduled": [base_sched],
                    "ended": [base_ended],
                }
            ),
            scrape_youtube_upcoming_post_by_id=mock.AsyncMock(
                return_value=None
            ),
            scrape_youtube_post_by_id=mock.AsyncMock(
                return_value=empty_enriched
            ),
        ):
            res = await youtube.scrape_youtube_test_stream("chan", "scheduled")
        self.assertEqual(res, {**base_ended, "timestamp": 1796600000})

        # Live stream in /test is enriched via watch page (timestamp + thumb)
        enriched_live: data.PostDict = {
            **base_live,
            "timestamp": 1796700000,
            "media_urls": ["https://img/live_max.jpg"],
        }
        with mock.patch.multiple(
            youtube,
            scrape_youtube_streams=mock.AsyncMock(
                return_value={
                    "live": [base_live],
                    "scheduled": [],
                    "ended": [base_ended],
                }
            ),
            scrape_youtube_post_by_id=mock.AsyncMock(
                return_value=enriched_live
            ),
        ):
            live_res = await youtube.scrape_youtube_test_stream("chan", "live")
        self.assertEqual(live_res, enriched_live)

        # enrich_youtube_post falls back gracefully on YouTubeScrapeError
        with mock.patch.object(
            youtube,
            "scrape_youtube_post_by_id",
            side_effect=youtube.YouTubeScrapeError("HTTP 503"),
        ):
            self.assertEqual(
                await youtube.enrich_youtube_post(base_live), base_live
            )


if __name__ == "__main__":
    unittest.main()
