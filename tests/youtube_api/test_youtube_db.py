import json
import sqlite3

import pytest

from myutils.youtube_api.youtube_db import YouTubeDB


# ============================================================
# Helpers
# ============================================================


def create_db(tmp_path):
    return YouTubeDB(tmp_path / "youtube.db")


def create_channel(db, channel_id="channel1", channel_title="Test Channel"):
    db.insert_channel(channel_id, channel_title)


def create_video(
    db,
    video_id="video1",
    title="Test Video",
    channel_id="channel1",
    published_at="2026-01-01T00:00:00Z",
    duration=None,
    thumbnail_default=None,
    thumbnail_medium=None,
    thumbnail_high=None,
):
    db.insert_video(
        {
            "video_id": video_id,
            "title": title,
            "channel_id": channel_id,
            "published_at": published_at,
            "duration": duration,
            "thumbnail_default": thumbnail_default,
            "thumbnail_medium": thumbnail_medium,
            "thumbnail_high": thumbnail_high,
        }
    )


# ============================================================
# Initialization
# ============================================================


def test_db_initialization_creates_tables(tmp_path):
    db = create_db(tmp_path)

    with db._connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                """
            ).fetchall()
        }

    assert "channels" in tables
    assert "videos" in tables


def test_db_initialization_adds_tags_to_existing_channels_table(tmp_path):
    db_path = tmp_path / "legacy-youtube.db"

    # Simulate a database created before channel tags were introduced.
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE channels (
                channel_id TEXT PRIMARY KEY,
                channel_title TEXT NOT NULL,
                thumbnail_default TEXT,
                thumbnail_medium TEXT,
                thumbnail_high TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO channels (channel_id, channel_title)
            VALUES (?, ?)
            """,
            ("channel1", "Existing Channel"),
        )

    db = YouTubeDB(db_path)

    with db._connect() as conn:
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(channels)").fetchall()
        }
        row = conn.execute(
            "SELECT channel_title, tags FROM channels WHERE channel_id = ?",
            ("channel1",),
        ).fetchone()

    assert "tags" in columns
    assert row == ("Existing Channel", None)
    assert db.get_channel_tags("channel1") == []


def test_db_initialization_creates_tags_column(tmp_path):
    db = create_db(tmp_path)

    with db._connect() as conn:
        columns = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(channels)"
            ).fetchall()
        }

    assert "tags" in columns


def test_db_initialization_creates_indexes(tmp_path):
    db = create_db(tmp_path)

    with db._connect() as conn:
        indexes = {
            row[1]
            for row in conn.execute(
                """
                SELECT type, name
                FROM sqlite_master
                WHERE type = 'index'
                """
            ).fetchall()
        }

    assert "idx_videos_channel_id" in indexes
    assert "idx_videos_published_at" in indexes


def test_db_enables_foreign_keys(tmp_path):
    db = create_db(tmp_path)

    with db._connect() as conn:
        foreign_keys = conn.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0]

    assert foreign_keys == 1


def test_db_initialization_adds_thumbnail_columns_to_existing_channels_table(tmp_path):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE channels (
                channel_id TEXT PRIMARY KEY,
                channel_title TEXT NOT NULL,
                tags TEXT
            )
        """)
        conn.execute(
            "INSERT INTO channels (channel_id, channel_title) VALUES (?, ?)",
            ("legacy-channel", "Legacy Channel"),
        )

    db = YouTubeDB(db_path)
    channel = db.get_channel_details_by_id("legacy-channel")

    assert channel == {
        "channel_id": "legacy-channel",
        "channel_title": "Legacy Channel",
        "thumbnail_default": None,
        "thumbnail_medium": None,
        "thumbnail_high": None,
    }


def test_upsert_channel_saves_and_updates_thumbnail_metadata(tmp_path):
    db = create_db(tmp_path)
    db.upsert_channel({
        "channel_id": "channel1",
        "channel_title": "Channel",
        "thumbnail_default": "default.jpg",
        "thumbnail_medium": "medium.jpg",
        "thumbnail_high": "high.jpg",
    })
    db.upsert_channel({
        "channel_id": "channel1",
        "channel_title": "Updated Channel",
        "thumbnail_default": None,
        "thumbnail_medium": "new-medium.jpg",
        "thumbnail_high": None,
    })

    assert db.get_channel_details_by_id("channel1") == {
        "channel_id": "channel1",
        "channel_title": "Updated Channel",
        "thumbnail_default": "default.jpg",
        "thumbnail_medium": "new-medium.jpg",
        "thumbnail_high": "high.jpg",
    }


# ============================================================
# insert_video / get_video_by_id
# ============================================================


def test_insert_and_get_video(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    create_video(
        db,
        video_id="video1",
        title="Test Video",
        duration=120,
    )

    result = db.get_video_by_id("video1")

    assert result is not None
    assert result[0] == "video1"
    assert result[1] == "Test Video"
    assert result[2] == "channel1"
    assert result[4] == 120


def test_get_video_by_id_returns_none_when_not_found(tmp_path):
    db = create_db(tmp_path)

    result = db.get_video_by_id("unknown")

    assert result is None


def test_get_video_details_by_id_returns_dictionary_with_channel_title(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, channel_title="Channel Name")
    create_video(
        db,
        title="Video Title",
        duration=240,
        thumbnail_high="high.jpg",
    )

    result = db.get_video_details_by_id("video1")

    assert result == {
        "video_id": "video1",
        "title": "Video Title",
        "channel_id": "channel1",
        "channel_title": "Channel Name",
        "published_at": "2026-01-01T00:00:00Z",
        "duration": 240,
        "thumbnail_default": None,
        "thumbnail_medium": None,
        "thumbnail_high": "high.jpg",
    }


def test_get_video_details_by_id_returns_none_when_not_found(tmp_path):
    db = create_db(tmp_path)

    assert db.get_video_details_by_id("unknown") is None


def test_insert_video_does_not_duplicate(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    video = {
        "video_id": "video1",
        "title": "Original Title",
        "channel_id": "channel1",
        "published_at": "2026-01-01T00:00:00Z",
        "duration": 120,
    }

    db.insert_video(video)
    db.insert_video(
        {
            **video,
            "title": "Updated Title",
            "duration": 240,
        }
    )

    result = db.get_video_by_id("video1")

    assert result[1] == "Original Title"
    assert result[4] == 120


def test_insert_video_requires_existing_channel(tmp_path):
    db = create_db(tmp_path)

    with pytest.raises(sqlite3.IntegrityError):
        create_video(
            db,
            channel_id="unknown-channel",
        )


def test_update_video_duration(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    create_video(
        db,
        duration=None,
    )

    db.update_video_duration("video1", 180)

    result = db.get_video_by_id("video1")

    assert result[4] == 180


def test_update_video_duration_does_nothing_for_unknown_video(tmp_path):
    db = create_db(tmp_path)

    db.update_video_duration("unknown", 180)

    assert db.get_video_by_id("unknown") is None


# ============================================================
# upsert_video
# ============================================================


def test_upsert_video_inserts_new_video(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    db.upsert_video(
        {
            "video_id": "video1",
            "title": "Test Video",
            "channel_id": "channel1",
            "published_at": "2026-01-01T00:00:00Z",
            "duration": 120,
        }
    )

    result = db.get_video_by_id("video1")

    assert result is not None
    assert result[0] == "video1"
    assert result[1] == "Test Video"
    assert result[2] == "channel1"
    assert result[4] == 120


def test_upsert_video_updates_existing_video(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    create_video(
        db,
        title="Old Title",
        published_at="2026-01-01T00:00:00Z",
        duration=120,
    )

    db.upsert_video(
        {
            "video_id": "video1",
            "title": "New Title",
            "channel_id": "channel1",
            "published_at": "2026-01-02T00:00:00Z",
            "duration": 240,
        }
    )

    result = db.get_video_by_id("video1")

    assert result[1] == "New Title"
    assert result[3] == "2026-01-02T00:00:00Z"
    assert result[4] == 240


def test_upsert_video_preserves_existing_duration_when_new_duration_is_none(
    tmp_path,
):
    db = create_db(tmp_path)
    create_channel(db)

    create_video(
        db,
        duration=120,
    )

    db.upsert_video(
        {
            "video_id": "video1",
            "title": "Updated Title",
            "channel_id": "channel1",
            "published_at": "2026-01-01T00:00:00Z",
            "duration": None,
        }
    )

    result = db.get_video_by_id("video1")

    assert result[1] == "Updated Title"
    assert result[4] == 120


def test_upsert_video_updates_thumbnails(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    create_video(
        db,
        thumbnail_default="old-default.jpg",
        thumbnail_medium="old-medium.jpg",
        thumbnail_high="old-high.jpg",
    )

    db.upsert_video(
        {
            "video_id": "video1",
            "title": "Updated Video",
            "channel_id": "channel1",
            "published_at": "2026-01-01T00:00:00Z",
            "duration": 120,
            "thumbnail_default": "new-default.jpg",
            "thumbnail_medium": "new-medium.jpg",
            "thumbnail_high": "new-high.jpg",
        }
    )

    result = db.get_video_by_id("video1")

    assert result[5] == "new-default.jpg"
    assert result[6] == "new-medium.jpg"
    assert result[7] == "new-high.jpg"


def test_upsert_video_requires_existing_channel(tmp_path):
    db = create_db(tmp_path)

    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_video(
            {
                "video_id": "video1",
                "title": "Test Video",
                "channel_id": "unknown-channel",
                "published_at": "2026-01-01T00:00:00Z",
                "duration": 120,
            }
        )


# ============================================================
# search_channels_by_title
# ============================================================


def test_search_channels_by_title(tmp_path):
    db = create_db(tmp_path)

    db.insert_channel("channel1", "Test Channel")
    db.insert_channel("channel2", "Another Channel")
    db.insert_channel("channel3", "Completely Different")

    result = db.search_channels_by_title("Channel")

    assert ("channel1", "Test Channel") in result
    assert ("channel2", "Another Channel") in result
    assert ("channel3", "Completely Different") not in result


def test_search_channels_by_title_returns_empty_when_no_match(tmp_path):
    db = create_db(tmp_path)

    db.insert_channel("channel1", "Test Channel")

    result = db.search_channels_by_title("Unknown")

    assert result == []


def test_search_channels_by_title_matches_partial_title(tmp_path):
    db = create_db(tmp_path)

    db.insert_channel("channel1", "Test Channel")
    db.insert_channel("channel2", "Another Channel")

    result = db.search_channels_by_title("Test")

    assert result == [("channel1", "Test Channel")]


# ============================================================
# insert_channel / get_channel_by_id
# ============================================================


def test_insert_and_get_channel(tmp_path):
    db = create_db(tmp_path)

    db.insert_channel("channel1", "Test Channel")

    result = db.get_channel_by_id("channel1")

    assert result == ("channel1", "Test Channel")


def test_get_channel_by_id_returns_none_when_not_found(tmp_path):
    db = create_db(tmp_path)

    result = db.get_channel_by_id("unknown")

    assert result is None


def test_insert_channel_does_not_update_existing_channel(tmp_path):
    db = create_db(tmp_path)

    db.insert_channel("channel1", "Original Title")
    db.insert_channel("channel1", "Updated Title")

    result = db.get_channel_by_id("channel1")

    assert result == ("channel1", "Original Title")


# ============================================================
# get_videos_by_channel_and_date
# ============================================================


def test_get_videos_by_channel_and_date_filters_channel_and_date(tmp_path):
    db = create_db(tmp_path)

    create_channel(db, "channel1", "Channel 1")
    create_channel(db, "channel2", "Channel 2")

    create_video(
        db,
        video_id="video1",
        title="Video 1",
        channel_id="channel1",
        published_at="2026-01-01T10:00:00Z",
    )
    create_video(
        db,
        video_id="video2",
        title="Video 2",
        channel_id="channel1",
        published_at="2026-01-02T10:00:00Z",
    )
    create_video(
        db,
        video_id="video3",
        title="Video 3",
        channel_id="channel1",
        published_at="2026-01-03T10:00:00Z",
    )
    create_video(
        db,
        video_id="video4",
        title="Video 4",
        channel_id="channel2",
        published_at="2026-01-02T10:00:00Z",
    )

    result = db.get_videos_by_channel_and_date(
        "channel1",
        "2026-01-01T00:00:00Z",
        "2026-01-03T00:00:00Z",
    )

    video_ids = [row[0] for row in result]

    assert video_ids == ["video2", "video1"]


def test_get_videos_by_channel_and_date_uses_end_exclusive_range(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    create_video(
        db,
        video_id="video1",
        published_at="2026-01-01T00:00:00Z",
    )
    create_video(
        db,
        video_id="video2",
        published_at="2026-01-02T00:00:00Z",
    )

    result = db.get_videos_by_channel_and_date(
        "channel1",
        "2026-01-01T00:00:00Z",
        "2026-01-02T00:00:00Z",
    )

    video_ids = [row[0] for row in result]

    assert video_ids == ["video1"]


def test_get_videos_by_channel_and_date_orders_newest_first(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    create_video(
        db,
        video_id="video1",
        published_at="2026-01-01T00:00:00Z",
    )
    create_video(
        db,
        video_id="video2",
        published_at="2026-01-03T00:00:00Z",
    )
    create_video(
        db,
        video_id="video3",
        published_at="2026-01-02T00:00:00Z",
    )

    result = db.get_videos_by_channel_and_date(
        "channel1",
        "2026-01-01T00:00:00Z",
        "2026-01-04T00:00:00Z",
    )

    video_ids = [row[0] for row in result]

    assert video_ids == ["video2", "video3", "video1"]


def test_get_videos_by_channel_and_date_returns_empty_when_no_match(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    create_video(
        db,
        published_at="2026-01-01T00:00:00Z",
    )

    result = db.get_videos_by_channel_and_date(
        "channel1",
        "2026-02-01T00:00:00Z",
        "2026-02-02T00:00:00Z",
    )

    assert result == []


# ============================================================
# Channel tags
# ============================================================


def test_update_and_get_channel_tags(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    tags = ["music", "live", "推し"]

    db.update_channel_tags("channel1", tags)

    assert db.get_channel_tags("channel1") == tags


def test_update_channel_tags_overwrites_existing_tags(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    db.update_channel_tags(
        "channel1",
        ["music", "live"],
    )

    db.update_channel_tags(
        "channel1",
        ["game", "stream"],
    )

    assert db.get_channel_tags("channel1") == [
        "game",
        "stream",
    ]


def test_update_channel_tags_accepts_empty_list(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    db.update_channel_tags("channel1", [])

    assert db.get_channel_tags("channel1") == []


def test_get_channel_tags_returns_empty_list_when_tags_are_unset(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    assert db.get_channel_tags("channel1") == []


def test_get_channel_tags_returns_empty_list_when_channel_does_not_exist(
    tmp_path,
):
    db = create_db(tmp_path)

    assert db.get_channel_tags("unknown") == []


def test_update_channel_tags_stores_json(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    tags = ["music", "日本語", "ライブ"]

    db.update_channel_tags("channel1", tags)

    with db._connect() as conn:
        row = conn.execute(
            "SELECT tags FROM channels WHERE channel_id = ?",
            ("channel1",),
        ).fetchone()

    assert json.loads(row[0]) == tags


# ============================================================
# Tag-based video cache filtering
# ============================================================


def test_list_tags_returns_unique_sorted_tags_across_channels(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Channel One")
    create_channel(db, "channel2", "Channel Two")
    create_channel(db, "channel3", "Channel Three")

    db.update_channel_tags("channel1", ["お気に入り", "ゲーム"])
    db.update_channel_tags("channel2", ["お気に入り", "雑談"])
    db.update_channel_tags("channel3", [])

    assert db.list_tags() == ["お気に入り", "ゲーム", "雑談"]


def test_list_channel_ids_by_tag_uses_exact_tag_match_and_channel_order(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Zulu Channel")
    create_channel(db, "channel2", "Alpha Channel")
    create_channel(db, "channel3", "Other Channel")

    db.update_channel_tags("channel1", ["game"])
    db.update_channel_tags("channel2", ["gameplay"])
    db.update_channel_tags("channel3", ["game"])

    assert db.list_channel_ids_by_tag("game") == ["channel3", "channel1"]


def test_list_channel_ids_by_tag_returns_empty_for_unknown_tag(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["music"])

    assert db.list_channel_ids_by_tag("unknown") == []


def test_list_channel_ids_by_tag_rejects_blank_tag(tmp_path):
    db = create_db(tmp_path)

    with pytest.raises(ValueError):
        db.list_channel_ids_by_tag("  ")


def test_list_video_details_filters_by_multiple_channel_ids(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Channel One")
    create_channel(db, "channel2", "Channel Two")
    create_channel(db, "channel3", "Channel Three")
    create_video(db, "video1", "First", "channel1")
    create_video(db, "video2", "Second", "channel2")
    create_video(db, "video3", "Third", "channel3")

    result = db.list_video_details(
        channel_ids=["channel1", "channel2", "channel1"],
    )

    # Both videos have the same published_at; the query breaks ties by video_id ASC.
    assert [item["video_id"] for item in result] == ["video1", "video2"]


def test_count_videos_filters_by_multiple_channel_ids(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Channel One")
    create_channel(db, "channel2", "Channel Two")
    create_channel(db, "channel3", "Channel Three")
    create_video(db, "video1", "First", "channel1")
    create_video(db, "video2", "Second", "channel2")
    create_video(db, "video3", "Third", "channel3")

    assert db.count_videos(channel_ids=["channel1", "channel2"]) == 2


def test_empty_channel_ids_match_no_videos(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    create_video(db)

    assert db.list_video_details(channel_ids=[]) == []
    assert db.count_videos(channel_ids=[]) == 0


def test_multiple_channel_ids_can_be_combined_with_other_filters(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Favorite One")
    create_channel(db, "channel2", "Favorite Two")
    create_channel(db, "channel3", "Other")
    create_video(db, "video1", "Target", "channel1", "2026-01-01T00:00:00Z")
    create_video(db, "video2", "Target", "channel2", "2026-01-02T00:00:00Z")
    create_video(db, "video3", "Target", "channel3", "2026-01-02T00:00:00Z")

    assert db.count_videos(
        keyword="Favorite",
        channel_ids=["channel1", "channel2"],
        start_date="2026-01-02",
    ) == 1


# ============================================================
# Video cache listing
# ============================================================


def test_list_video_details_returns_joined_rows_newest_first(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Channel One")
    create_channel(db, "channel2", "Channel Two")
    create_video(db, "video1", "Older Video", "channel1", "2026-01-01T00:00:00Z")
    create_video(db, "video2", "Newer Video", "channel2", "2026-01-02T00:00:00Z")

    result = db.list_video_details(limit=10, offset=0)

    assert [item["video_id"] for item in result] == ["video2", "video1"]
    assert result[0]["channel_title"] == "Channel Two"


def test_list_video_details_filters_by_video_title_channel_and_id(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Favorite Channel")
    create_channel(db, "channel2", "Other Channel")
    create_video(db, "abc123", "A video", "channel1")
    create_video(db, "xyz789", "Another video", "channel2")

    assert [v["video_id"] for v in db.list_video_details(keyword="Favorite")] == ["abc123"]
    assert [v["video_id"] for v in db.list_video_details(keyword="xyz")] == ["xyz789"]


def test_list_video_details_applies_limit_and_offset(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    for index in range(5):
        create_video(
            db,
            video_id=f"video{index}",
            published_at=f"2026-01-0{index + 1}T00:00:00Z",
        )

    result = db.list_video_details(limit=2, offset=1)

    assert [item["video_id"] for item in result] == ["video3", "video2"]


def test_count_videos_and_channels_support_search(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Favorite Channel")
    create_channel(db, "channel2", "Other Channel")
    create_video(db, "video1", "First", "channel1")
    create_video(db, "video2", "Second", "channel1")
    create_video(db, "video3", "Third", "channel2")

    assert db.count_videos() == 3
    assert db.count_videos(keyword="Favorite") == 2
    assert db.count_channels() == 2



def test_insert_channel_tag_adds_tag_and_strips_whitespace(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)

    result = db.insert_channel_tag("channel1", "  勉強  ")

    assert result == ["勉強"]
    assert db.get_channel_tags("channel1") == ["勉強"]


def test_insert_channel_tag_rejects_duplicate_tag(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強"])

    with pytest.raises(ValueError, match="既に登録"):
        db.insert_channel_tag("channel1", " 勉強 ")

    assert db.get_channel_tags("channel1") == ["勉強"]


@pytest.mark.parametrize("tag", ["", "   ", None, 123])
def test_insert_channel_tag_rejects_invalid_tag(tmp_path, tag):
    db = create_db(tmp_path)
    create_channel(db)

    with pytest.raises(ValueError):
        db.insert_channel_tag("channel1", tag)

    assert db.get_channel_tags("channel1") == []


def test_insert_channel_tag_rejects_unknown_channel(tmp_path):
    db = create_db(tmp_path)

    with pytest.raises(ValueError, match="チャンネルが存在しません"):
        db.insert_channel_tag("unknown", "勉強")


def test_delete_channel_tag_removes_only_target_tag(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強", "音楽", "ゲーム"])

    result = db.delete_channel_tag("channel1", " 音楽 ")

    assert result == ["勉強", "ゲーム"]
    assert db.get_channel_tags("channel1") == ["勉強", "ゲーム"]


def test_delete_channel_tag_allows_empty_tag_list(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強"])

    assert db.delete_channel_tag("channel1", "勉強") == []
    assert db.get_channel_tags("channel1") == []


def test_delete_channel_tag_rejects_missing_tag(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強"])

    with pytest.raises(ValueError, match="削除対象"):
        db.delete_channel_tag("channel1", "音楽")

    assert db.get_channel_tags("channel1") == ["勉強"]


def test_update_channel_tag_renames_tag_in_place(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強", "音楽"])

    result = db.update_channel_tag("channel1", "勉強", " 学習 ")

    assert result == ["学習", "音楽"]
    assert db.get_channel_tags("channel1") == ["学習", "音楽"]


def test_update_channel_tag_rejects_duplicate_new_name(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強", "音楽"])

    with pytest.raises(ValueError, match="既に登録"):
        db.update_channel_tag("channel1", "勉強", " 音楽 ")

    assert db.get_channel_tags("channel1") == ["勉強", "音楽"]


def test_update_channel_tag_rejects_missing_old_tag(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強"])

    with pytest.raises(ValueError, match="更新対象"):
        db.update_channel_tag("channel1", "音楽", "学習")

    assert db.get_channel_tags("channel1") == ["勉強"]


def test_update_channel_tag_rejects_unknown_channel(tmp_path):
    db = create_db(tmp_path)

    with pytest.raises(ValueError, match="チャンネルが存在しません"):
        db.update_channel_tag("unknown", "勉強", "学習")


def test_update_channel_tag_rejects_empty_new_name(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強"])

    with pytest.raises(ValueError):
        db.update_channel_tag("channel1", "勉強", "  ")

    assert db.get_channel_tags("channel1") == ["勉強"]


def test_update_channel_tag_same_name_is_noop(tmp_path):
    db = create_db(tmp_path)
    create_channel(db)
    db.update_channel_tags("channel1", ["勉強"])

    assert db.update_channel_tag("channel1", "勉強", " 勉強 ") == ["勉強"]


def test_same_tag_can_be_used_by_different_channels(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Channel 1")
    create_channel(db, "channel2", "Channel 2")

    assert db.insert_channel_tag("channel1", "勉強") == ["勉強"]
    assert db.insert_channel_tag("channel2", "勉強") == ["勉強"]
    assert db.get_channel_tags("channel1") == ["勉強"]
    assert db.get_channel_tags("channel2") == ["勉強"]


def test_list_all_channels_includes_channels_without_videos_and_tags(tmp_path):
    db = create_db(tmp_path)
    create_channel(db, "channel1", "Channel With Video")
    create_channel(db, "channel2", "Channel Without Video")
    create_video(db, channel_id="channel1")
    db.update_channel_tags("channel2", ["勉強", "音楽"])

    result = db.list_all_channels()

    assert result == [
        {
            "channel_id": "channel1",
            "channel_title": "Channel With Video",
            "video_count": 1,
            "tags": [],
        },
        {
            "channel_id": "channel2",
            "channel_title": "Channel Without Video",
            "video_count": 0,
            "tags": ["勉強", "音楽"],
        },
    ]
