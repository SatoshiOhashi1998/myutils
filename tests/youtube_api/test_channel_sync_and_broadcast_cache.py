from unittest.mock import MagicMock

from myutils.youtube_api.fetch_youtube_data import YouTubeAPI
from myutils.youtube_api.youtube_db import YouTubeDB


def make_api(tmp_path):
    return YouTubeAPI(
        client=MagicMock(),
        db=YouTubeDB(tmp_path / "youtube.db"),
    )


def playlist_item(video_id="video1", published_at="2026-01-02T00:00:00Z"):
    return {
        "snippet": {
            "title": "Test video",
            "videoOwnerChannelId": "channel1",
            "resourceId": {"videoId": video_id},
            "thumbnails": {"default": {"url": "thumb.jpg"}},
        },
        "contentDetails": {"videoPublishedAt": published_at},
    }


def channel_response():
    return {
        "items": [{
            "id": "channel1",
            "snippet": {"title": "Test channel"},
            "contentDetails": {
                "relatedPlaylists": {"uploads": "uploads1"}
            },
        }]
    }


def test_channel_sync_state_round_trip(tmp_path):
    db = YouTubeDB(tmp_path / "youtube.db")
    db.insert_channel("channel1", "Test channel")

    db.set_channel_sync_state(
        "channel1",
        uploads_playlist_id="uploads1",
        oldest_synced_at="2025-01-01T00:00:00Z",
        newest_synced_at="2026-01-01T00:00:00Z",
    )
    db.set_channel_sync_state(
        "channel1",
        newest_synced_at="2026-02-01T00:00:00Z",
    )

    assert db.get_channel_sync_state("channel1") == (
        "channel1",
        "uploads1",
        "2025-01-01T00:00:00Z",
        "2026-02-01T00:00:00Z",
    )


def test_sync_channel_videos_uses_uploads_playlist_and_saves_cache(tmp_path):
    api = make_api(tmp_path)
    api.client.call.side_effect = [
        channel_response(),
        {
            "items": [playlist_item()],
        },
    ]

    assert api.sync_channel_videos(
        "channel1",
        "2026-01-01T00:00:00Z",
        "2026-01-03T00:00:00Z",
    )

    cached = api.db.get_video_by_id("video1")
    assert cached is not None
    assert cached[1] == "Test video"
    assert cached[2] == "channel1"
    assert cached[5] == "thumb.jpg"
    state = api.db.get_channel_sync_state("channel1")
    assert state[1] == "uploads1"
    assert state[3] == "2026-01-03T00:00:00Z"


def test_refresh_channel_videos_sets_complete_sync_range(tmp_path):
    api = make_api(tmp_path)
    api.client.call.side_effect = [
        channel_response(),
        {"items": [playlist_item()]},
    ]

    assert api.refresh_channel_videos(
        "channel1",
        "2026-01-01T00:00:00Z",
        "2026-01-03T00:00:00Z",
    )

    state = api.db.get_channel_sync_state("channel1")
    assert state[2:] == (
        "2026-01-01T00:00:00Z",
        "2026-01-03T00:00:00Z",
    )
    assert api.is_channel_sync_complete(
        "channel1",
        "2026-01-01T00:00:00Z",
        "2026-01-03T00:00:00Z",
    )


def test_live_broadcast_lookup_is_cached(tmp_path):
    api = make_api(tmp_path)
    api.db.insert_channel("channel1", "Test channel")
    api.db.insert_video({
        "video_id": "video1",
        "title": "Test video",
        "channel_id": "channel1",
    })
    api.client.call.return_value = {
        "items": [{
            "id": "video1",
            "liveStreamingDetails": {"actualStartTime": "2026-01-01T00:00:00Z"},
        }]
    }

    assert api.get_live_broadcast_video_ids(["video1"]) == {"video1"}
    assert api.get_live_broadcast_video_ids(["video1"]) == {"video1"}
    api.client.call.assert_called_once()
