# fetch_youtube_data.py
# ---------------------------------------------
# YouTube Data API

from datetime import date, datetime, time, timezone

from .converters import (
    channel_from_api_item,
    parse_duration,
    video_from_api_item,
    video_from_search_item,
)


def to_utc_z(value, end_date=False):
    """Convert a date/time value to a UTC RFC 3339 string ending in Z.

    Naive datetime values and naive ISO datetime strings are treated as UTC
    for backward compatibility. Date-only values represent midnight unless
    end_date is True, in which case they represent the final second of that
    day. ISO datetime strings with an explicit offset are converted to UTC.
    """
    if value is None:
        return None

    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(
            value,
            time(23, 59, 59) if end_date else time.min,
        )
    elif isinstance(value, str):
        try:
            parsed_date = date.fromisoformat(value)
        except ValueError:
            try:
                dt = datetime.fromisoformat(
                    value[:-1] + "+00:00" if value.endswith("Z") else value
                )
            except ValueError:
                return value if value.endswith("Z") else value + "Z"
        else:
            dt = datetime.combine(
                parsed_date,
                time(23, 59, 59) if end_date else time.min,
            )
    else:
        return value

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)

    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# Backward-compatible private alias used internally by this module.
_to_utc_z = to_utc_z


def _chunks(values, size):
    for i in range(0, len(values), size):
        yield values[i:i + size]


class YouTubeAPI:
    def __init__(self, client, db):
        self.client = client
        self.db = db

    # -----------------------------------------
    # Cache
    # -----------------------------------------

    def get_video_with_cache(self, video_id, force_refresh=False):
        """動画情報をDB優先で取得する。必要に応じてAPIから強制更新する。"""
        return self.get_video_details_with_cache(
            video_id,
            force_refresh=force_refresh,
        )

    def get_channel_details_with_cache(self, channel_id, force_refresh=False):
        """チャンネル情報とアイコンURLをキャッシュ付きで取得する。"""
        if not force_refresh:
            result = self.db.get_channel_details_by_id(channel_id)
            if result and any(
                result.get(key)
                for key in (
                    "thumbnail_default",
                    "thumbnail_medium",
                    "thumbnail_high",
                )
            ):
                return result

        response = self.client.call(
            "channels",
            "list",
            part="snippet",
            id=channel_id,
        )
        items = response.get("items", [])
        if not items:
            return None

        channel = channel_from_api_item(items[0])
        self.db.upsert_channel(channel)
        return self.db.get_channel_details_by_id(channel_id)

    def get_channel_with_cache(self, channel_id):
        """従来互換のチャンネル情報取得。戻り値は(channel_id, channel_title)。"""
        result = self.db.get_channel_by_id(channel_id)
        if result:
            return result

        details = self.get_channel_details_with_cache(channel_id)
        if not details:
            return None

        return (
            details["channel_id"],
            details["channel_title"],
        )

    # -----------------------------------------
    # Fetch / Save Videos
    # -----------------------------------------

    def fetch_and_save_videos_from_channel(
        self,
        channel_id,
        published_after=None,
        published_before=None,
        max_results=50,
        get_duration=False,
    ):
        channel_info = self.get_channel_with_cache(channel_id)

        if not channel_info:
            print(f"Channel {channel_id} not found")
            return

        next_page_token = None

        while True:
            response = self.client.call(
                "search",
                "list",
                part="id,snippet",
                channelId=channel_id,
                maxResults=max_results,
                order="date",
                publishedAfter=_to_utc_z(published_after),
                publishedBefore=_to_utc_z(published_before),
                pageToken=next_page_token,
                type="video",
            )

            video_ids = []
            for item in response.get("items", []):
                video = video_from_search_item(item, channel_id)
                self.db.insert_video(video)
                video_ids.append(video["video_id"])

            if get_duration and video_ids:
                self.fetch_and_update_video_details(video_ids)

            next_page_token = response.get("nextPageToken")
            if not next_page_token:
                break

    def get_channel_videos_with_cache(self, channel_id, start_date, end_date):
        start = _to_utc_z(start_date)
        end = _to_utc_z(end_date)

        results = self.db.get_videos_by_channel_and_date(
            channel_id,
            start,
            end,
        )
        if results:
            return results

        self.fetch_and_save_videos_from_channel(
            channel_id,
            published_after=start,
            published_before=end,
        )

        return self.db.get_videos_by_channel_and_date(
            channel_id,
            start,
            end,
        )

    # -----------------------------------------
    # Update Video Details
    # -----------------------------------------

    def fetch_and_update_video_details(self, video_ids):
        for batch_ids in _chunks(video_ids, 50):
            response = self.client.call(
                "videos",
                "list",
                part="contentDetails",
                id=",".join(batch_ids),
            )

            for item in response.get("items", []):
                duration_sec = parse_duration(
                    item["contentDetails"]["duration"]
                )
                self.db.update_video_duration(item["id"], duration_sec)

    def refresh_channel_videos_by_date(
        self,
        channel_id,
        start_date,
        end_date,
        get_duration=True,
        max_results=50,
    ):
        """指定チャンネルの公開日範囲の動画をAPIから再取得してキャッシュを更新する。

        start_date/end_date は日本時間の日付（YYYY-MM-DD）として扱う。
        end_date 当日を含めるため、publishedBefore には翌日0時を指定する。
        """
        import re
        from datetime import date, datetime, time, timedelta

        if not isinstance(channel_id, str) or not re.fullmatch(
            r"UC[A-Za-z0-9_-]{22}", channel_id
        ):
            raise ValueError("有効なYouTubeチャンネルIDを指定してください。")

        try:
            start = date.fromisoformat(str(start_date))
            end = date.fromisoformat(str(end_date))
        except (TypeError, ValueError):
            raise ValueError("日付はYYYY-MM-DD形式で指定してください。") from None

        if start > end:
            raise ValueError("開始日は終了日以前の日付を指定してください。")

        # Japan does not observe daylight saving time; using a fixed UTC+9
        # offset avoids relying on OS timezone databases (not bundled on some
        # Windows Python installations).
        jst = timezone(timedelta(hours=9))
        published_after = datetime.combine(
            start, time.min, tzinfo=jst
        ).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        published_before = datetime.combine(
            end + timedelta(days=1), time.min, tzinfo=jst
        ).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        channel = self.get_channel_details_with_cache(
            channel_id, force_refresh=True
        )
        if not channel:
            raise ValueError(f"チャンネルが見つかりません: {channel_id}")

        fetched_videos = []
        next_page_token = None
        page_size = min(max(int(max_results), 1), 50)

        while True:
            response = self.client.call(
                "search",
                "list",
                part="id,snippet",
                channelId=channel_id,
                maxResults=page_size,
                order="date",
                publishedAfter=published_after,
                publishedBefore=published_before,
                pageToken=next_page_token,
                type="video",
            )

            for item in response.get("items", []):
                video = video_from_search_item(item, channel_id)
                if not video.get("video_id"):
                    continue
                fetched_videos.append(video)

            next_page_token = response.get("nextPageToken")
            if not next_page_token:
                break

        inserted_count = 0
        updated_count = 0
        video_ids = []

        for video in fetched_videos:
            existing = self.db.get_video_by_id(video["video_id"])
            if existing is None:
                inserted_count += 1
            else:
                updated_count += 1
            self.db.upsert_video(video)
            video_ids.append(video["video_id"])

        if get_duration and video_ids:
            self.fetch_and_update_video_details(video_ids)

        return {
            "channel_id": channel_id,
            "channel_title": channel.get("channel_title"),
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "fetched_count": len(fetched_videos),
            "inserted_count": inserted_count,
            "updated_count": updated_count,
        }

    # -----------------------------------------
    # Search
    # -----------------------------------------

    def search_videos(
        self,
        query=None,
        channel_id=None,
        published_after=None,
        published_before=None,
        event_type=None,
        max_results=50,
        order="date",
        page_token=None,
    ):
        params = {
            "part": "snippet",
            "type": "video",
            "maxResults": max_results,
            "order": order,
        }

        if query is not None:
            params["q"] = query
        if channel_id is not None:
            params["channelId"] = channel_id
        if published_after is not None:
            params["publishedAfter"] = _to_utc_z(published_after)
        if published_before is not None:
            params["publishedBefore"] = _to_utc_z(published_before)
        if event_type is not None:
            params["eventType"] = event_type
        if page_token is not None:
            params["pageToken"] = page_token

        return self.client.call("search", "list", **params)

    # -----------------------------------------
    # Video Details
    # -----------------------------------------

    def get_video_details(self, video_id, part="snippet,contentDetails"):
        response = self.client.call(
            "videos",
            "list",
            part=part,
            id=video_id,
        )
        items = response.get("items", [])
        return items[0] if items else None

    def get_video_details_with_cache(
        self,
        video_id,
        part="snippet,contentDetails",
        force_refresh=False,
    ):
        """動画詳細をDB優先で取得し、force_refresh時はAPIから更新する。

        戻り値はDB/APIのどちらから取得した場合も同じ辞書形式。
        """
        if not force_refresh:
            cached = self.db.get_video_details_by_id(video_id)
            if cached:
                return cached

        item = self.get_video_details(video_id, part=part)
        if item is None:
            return None

        snippet = item.get("snippet", {})
        channel_id = snippet.get("channelId")
        channel_title = snippet.get("channelTitle")
        video = video_from_api_item(item)

        if channel_id and channel_title:
            # Keep the existing lightweight video-detail flow independent
            # from the optional channel-icon metadata request.
            self.db.upsert_channel({
                "channel_id": channel_id,
                "channel_title": channel_title,
            })
            self.db.upsert_video(video)
            return self.db.get_video_details_by_id(video_id)

        # Return the normalized API data even when it cannot be cached because
        # the response lacks the channel fields required by the DB schema.
        return {
            **video,
            "channel_title": channel_title,
        }

    # -----------------------------------------
    # Playlist
    # -----------------------------------------

    def get_playlist_items(self, playlist_id, max_results=50, page_token=None):
        params = {
            "part": "snippet",
            "playlistId": playlist_id,
            "maxResults": max_results,
        }
        if page_token is not None:
            params["pageToken"] = page_token

        return self.client.call("playlistItems", "list", **params)

    # -----------------------------------------
    # Live Streaming
    # -----------------------------------------

    def get_live_streaming_video_ids(self, video_ids):
        live_video_ids = set()

        for batch_ids in _chunks(video_ids, 50):
            if not batch_ids:
                continue

            response = self.client.call(
                "videos",
                "list",
                part="liveStreamingDetails",
                id=",".join(batch_ids),
            )
            for item in response.get("items", []):
                if "liveStreamingDetails" in item:
                    live_video_ids.add(item["id"])

        return live_video_ids
