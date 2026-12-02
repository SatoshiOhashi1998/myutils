from myutils.youtube_api.fetch_youtube_data import YouTubeAPI


CHANNEL_ID = "UC1234567890123456789012"


class FakeDB:
    def __init__(self):
        self.channels = {}
        self.videos = {
            "existing01": ("existing01", "old title"),
        }
        self.durations = {}

    def upsert_channel(self, channel):
        self.channels[channel["channel_id"]] = channel

    def get_channel_details_by_id(self, channel_id):
        return self.channels.get(channel_id)

    def get_video_by_id(self, video_id):
        return self.videos.get(video_id)

    def upsert_video(self, video):
        self.videos[video["video_id"]] = video

    def update_video_duration(self, video_id, duration):
        self.durations[video_id] = duration


class FakeClient:
    def __init__(self):
        self.search_calls = []
        self.search_page = 0

    def call(self, resource, method, **kwargs):
        if resource == "channels":
            return {
                "items": [{
                    "id": CHANNEL_ID,
                    "snippet": {
                        "title": "Test Channel",
                        "thumbnails": {},
                    },
                }]
            }

        if resource == "search":
            self.search_calls.append(kwargs)
            self.search_page += 1
            if self.search_page == 1:
                return {
                    "items": [
                        {
                            "id": {"videoId": "existing01"},
                            "snippet": {
                                "title": "Updated title",
                                "publishedAt": "2026-11-10T00:00:00Z",
                                "channelTitle": "Test Channel",
                                "thumbnails": {},
                            },
                        }
                    ],
                    "nextPageToken": "next",
                }
            return {
                "items": [
                    {
                        "id": {"videoId": "newvideo01"},
                        "snippet": {
                            "title": "New video",
                            "publishedAt": "2026-11-11T00:00:00Z",
                            "channelTitle": "Test Channel",
                            "thumbnails": {},
                        },
                    }
                ]
            }

        if resource == "videos":
            return {
                "items": [
                    {
                        "id": "existing01",
                        "contentDetails": {"duration": "PT1M"},
                    },
                    {
                        "id": "newvideo01",
                        "contentDetails": {"duration": "PT2M"},
                    },
                ]
            }

        raise AssertionError(f"Unexpected API call: {resource}.{method}")


def test_refresh_channel_videos_by_date_updates_all_pages_and_durations():
    db = FakeDB()
    client = FakeClient()
    api = YouTubeAPI(client, db)

    result = api.refresh_channel_videos_by_date(
        CHANNEL_ID,
        "2026-11-01",
        "2026-11-30",
    )

    assert result == {
        "channel_id": CHANNEL_ID,
        "channel_title": "Test Channel",
        "start_date": "2026-11-01",
        "end_date": "2026-11-30",
        "fetched_count": 2,
        "inserted_count": 1,
        "updated_count": 1,
    }
    assert len(client.search_calls) == 2
    assert client.search_calls[0]["publishedAfter"] == "2026-10-31T15:00:00Z"
    assert client.search_calls[0]["publishedBefore"] == "2026-11-30T15:00:00Z"
    assert db.videos["existing01"]["title"] == "Updated title"
    assert db.durations == {"existing01": 60, "newvideo01": 120}


def test_refresh_channel_videos_by_date_rejects_invalid_channel_and_range():
    api = YouTubeAPI(FakeClient(), FakeDB())

    try:
        api.refresh_channel_videos_by_date("invalid", "2026-11-01", "2026-11-30")
    except ValueError as error:
        assert "チャンネルID" in str(error)
    else:
        raise AssertionError("Invalid channel ID should raise ValueError")

    try:
        api.refresh_channel_videos_by_date(
            CHANNEL_ID, "2026-12-01", "2026-11-30"
        )
    except ValueError as error:
        assert "開始日" in str(error)
    else:
        raise AssertionError("Invalid date range should raise ValueError")
