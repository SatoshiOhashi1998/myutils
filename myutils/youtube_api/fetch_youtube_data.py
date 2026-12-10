# fetch_youtube_data.py
# ---------------------------------------------
# YouTube Data API

from datetime import date, datetime, time, timedelta, timezone

from .converters import (
    channel_from_api_item,
    parse_duration,
    video_from_api_item,
    video_from_search_item,
    video_from_playlist_item,
)


def to_utc_z(value, end_date=False):
    """Convert a date/time value to a UTC RFC 3339 string ending in Z.

    Date-only values represent midnight. When end_date is True, the exclusive
    upper boundary is midnight at the start of the following day. Naive
    datetimes are treated as UTC; timezone-aware datetimes are converted to UTC.
    """
    if value is None:
        return None

    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        target_date = value + timedelta(days=1) if end_date else value
        dt = datetime.combine(target_date, time.min)
    elif isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            raise ValueError("date is required")

        try:
            parsed_date = datetime.strptime(normalized, "%Y-%m-%d").date()
        except ValueError:
            try:
                dt = datetime.fromisoformat(
                    normalized[:-1] + "+00:00"
                    if normalized.endswith(("Z", "z"))
                    else normalized
                )
            except ValueError as exc:
                raise ValueError(f"invalid date: {value}") from exc
        else:
            target_date = (
                parsed_date + timedelta(days=1) if end_date else parsed_date
            )
            dt = datetime.combine(target_date, time.min)
    else:
        raise TypeError("value must be a date, datetime, string, or None")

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


    # ------------------------------------------------------------
    # Uploads playlist and incremental channel synchronization
    # ------------------------------------------------------------

    def get_channel_uploads_playlist_id(self, channel_id):
        state = self.db.get_channel_sync_state(channel_id)
        if state and state[1]:
            return state[1]

        response = self.client.call(
            "channels", "list",
            part="contentDetails,snippet",
            id=channel_id,
        )
        items = response.get("items", [])
        if not items:
            return None

        item = items[0]
        uploads_id = (
            item.get("contentDetails", {})
            .get("relatedPlaylists", {})
            .get("uploads")
        )
        if not uploads_id:
            return None

        snippet = item.get("snippet", {})
        channel = channel_from_api_item(item)
        self.db.upsert_channel(channel)
        self.db.set_channel_sync_state(
            channel_id, uploads_playlist_id=uploads_id
        )
        return uploads_id

    def _fetch_channel_uploads_playlist_id(self, channel_id):
        """キャッシュを使わずUploads Playlist IDを再取得する。"""
        response = self.client.call(
            "channels", "list",
            part="contentDetails,snippet",
            id=channel_id,
        )
        items = response.get("items", [])
        if not items:
            return None
        item = items[0]
        uploads_id = (
            item.get("contentDetails", {})
            .get("relatedPlaylists", {})
            .get("uploads")
        )
        if not uploads_id:
            return None
        self.db.upsert_channel(channel_from_api_item(item))
        return uploads_id

    def get_playlist_videos(self, playlist_id, max_results=50, page_token=None):
        params = {
            "part": "snippet,contentDetails",
            "playlistId": playlist_id,
            "maxResults": min(max(int(max_results), 1), 50),
        }
        if page_token is not None:
            params["pageToken"] = page_token
        return self.client.call("playlistItems", "list", **params)

    def is_channel_sync_complete(self, channel_id, start_date, end_date):
        state = self.db.get_channel_sync_state(channel_id)
        if not state or not state[2] or not state[3]:
            return False
        start = _to_utc_z(start_date)
        end = _to_utc_z(end_date)
        return state[2] <= start and state[3] >= end

    def refresh_channel_videos(
        self, channel_id, start_date, end_date, max_results=50
    ):
        """指定範囲をUploads Playlistから再走査し、キャッシュを更新する。"""
        start = _to_utc_z(start_date)
        end = _to_utc_z(end_date)
        playlist_id = self._fetch_channel_uploads_playlist_id(channel_id)
        if not playlist_id:
            return False

        page_token = None
        while True:
            response = self.get_playlist_videos(
                playlist_id, max_results=max_results, page_token=page_token
            )
            items = response.get("items", [])
            reached_start = False
            for item in items:
                video = video_from_playlist_item(item)
                published_at = video.get("published_at")
                video_id = video.get("video_id")
                if not video_id or not published_at:
                    continue
                video["channel_id"] = video.get("channel_id") or channel_id
                if start <= published_at < end:
                    self.db.upsert_video(video)
                elif published_at < start:
                    reached_start = True
            if reached_start or not items:
                break
            page_token = response.get("nextPageToken")
            if not page_token:
                break

        self.db.set_channel_sync_state(
            channel_id,
            uploads_playlist_id=playlist_id,
            oldest_synced_at=start,
            newest_synced_at=end,
        )
        return True

    def sync_channel_videos(
        self, channel_id, start_date, end_date, max_results=50
    ):
        """未同期の期間だけUploads Playlistを走査して動画キャッシュを補完する。"""
        start = _to_utc_z(start_date)
        end = _to_utc_z(end_date)
        if self.is_channel_sync_complete(channel_id, start, end):
            return True

        playlist_id = self.get_channel_uploads_playlist_id(channel_id)
        if not playlist_id:
            return False

        page_token = None
        oldest_seen = None
        while True:
            response = self.get_playlist_videos(
                playlist_id, max_results=max_results, page_token=page_token
            )
            items = response.get("items", [])
            if not items:
                break

            reached_start = False
            for item in items:
                video = video_from_playlist_item(item)
                published_at = video.get("published_at")
                video_id = video.get("video_id")
                if not video_id or not published_at:
                    continue
                video["channel_id"] = video.get("channel_id") or channel_id
                if start <= published_at < end:
                    self.db.upsert_video(video)
                oldest_seen = published_at

            if oldest_seen and oldest_seen < start:
                reached_start = True
            if reached_start:
                break
            page_token = response.get("nextPageToken")
            if not page_token:
                break

        # newest_synced_at is advanced only after a successful complete scan.
        self.db.set_channel_sync_state(
            channel_id,
            uploads_playlist_id=playlist_id,
            newest_synced_at=end,
        )
        return True

    def get_live_broadcast_video_ids(self, video_ids):
        """ライブ配信アーカイブに該当する動画IDをキャッシュ付きで返す。"""
        video_ids = list(dict.fromkeys(video_ids))
        live_ids = set()
        missing = []
        for video_id in video_ids:
            state = self.db.get_video_broadcast_state(video_id)
            if state is None:
                missing.append(video_id)
            elif state["is_live_broadcast"]:
                live_ids.add(video_id)

        checked_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for batch in _chunks(missing, 50):
            response = self.client.call(
                "videos", "list",
                part="liveStreamingDetails",
                id=",".join(batch),
            )
            returned = set()
            for item in response.get("items", []):
                video_id = item["id"]
                returned.add(video_id)
                is_live = "liveStreamingDetails" in item
                self.db.set_video_broadcast_state(video_id, is_live, checked_at)
                if is_live:
                    live_ids.add(video_id)
            # APIで返らなかったIDは未判定のまま残す。
        return live_ids

