import os
import json
import sqlite3
from dotenv import load_dotenv

load_dotenv()


class YouTubeDB:
    def __init__(self, db_path=None):
        self.db_path = db_path or os.getenv("YOUTUBE_DB_PATH", "youtube.db")
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_db(self):
        with self._connect() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                channel_id TEXT PRIMARY KEY,
                channel_title TEXT NOT NULL,
                thumbnail_default TEXT,
                thumbnail_medium TEXT,
                thumbnail_high TEXT,
                tags TEXT
            );
            """)

            # Existing databases are upgraded in place; no cached data is dropped.
            # Re-read the schema for each column because another application
            # process may have completed the same migration concurrently.
            for column in (
                "thumbnail_default",
                "thumbnail_medium",
                "thumbnail_high",
                "tags",
            ):
                columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(channels)"
                    ).fetchall()
                }
                if column in columns:
                    continue

                try:
                    conn.execute(
                        f"ALTER TABLE channels ADD COLUMN {column} TEXT"
                    )
                except sqlite3.OperationalError:
                    # A second process may have added the column between the
                    # schema check and ALTER TABLE. Ignore only that case.
                    columns = {
                        row[1]
                        for row in conn.execute(
                            "PRAGMA table_info(channels)"
                        ).fetchall()
                    }
                    if column not in columns:
                        raise

            conn.execute("""
            CREATE TABLE IF NOT EXISTS videos (
                video_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                published_at TEXT,
                duration INTEGER,
                thumbnail_default TEXT,
                thumbnail_medium TEXT,
                thumbnail_high TEXT,
                FOREIGN KEY (channel_id) REFERENCES channels(channel_id)
            );
            """)

            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_videos_channel_id ON videos(channel_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_videos_published_at ON videos(published_at DESC);"
            )

            conn.execute("""
                CREATE TABLE IF NOT EXISTS channel_sync_state (
                    channel_id TEXT PRIMARY KEY,
                    uploads_playlist_id TEXT,
                    oldest_synced_at TEXT,
                    newest_synced_at TEXT,
                    FOREIGN KEY (channel_id) REFERENCES channels(channel_id) ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS video_broadcast_state (
                    video_id TEXT PRIMARY KEY,
                    is_live_broadcast INTEGER NOT NULL,
                    checked_at TEXT NOT NULL,
                    FOREIGN KEY (video_id) REFERENCES videos(video_id) ON DELETE CASCADE
                )
            """)
            # Migrate the legacy live-state cache without deleting its source table.
            legacy_table = conn.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'video_live_state'
                """
            ).fetchone()
            if legacy_table:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO video_broadcast_state (
                        video_id, is_live_broadcast, checked_at
                    )
                    SELECT video_id, is_live, checked_at
                    FROM video_live_state
                    """
                )

    def insert_channel(self, channel_id, channel_title):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO channels (channel_id, channel_title)
                VALUES (?, ?)
                """,
                (channel_id, channel_title),
            )

    def upsert_channel(self, channel):
        """Insert or refresh channel metadata without erasing existing optional values."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO channels (
                    channel_id, channel_title,
                    thumbnail_default, thumbnail_medium, thumbnail_high
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    channel_title = excluded.channel_title,
                    thumbnail_default = COALESCE(
                        excluded.thumbnail_default, channels.thumbnail_default
                    ),
                    thumbnail_medium = COALESCE(
                        excluded.thumbnail_medium, channels.thumbnail_medium
                    ),
                    thumbnail_high = COALESCE(
                        excluded.thumbnail_high, channels.thumbnail_high
                    )
                """,
                (
                    channel["channel_id"],
                    channel.get("channel_title", ""),
                    channel.get("thumbnail_default"),
                    channel.get("thumbnail_medium"),
                    channel.get("thumbnail_high"),
                ),
            )

    def insert_video(self, video):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO videos (
                    video_id, title, channel_id, published_at, duration,
                    thumbnail_default, thumbnail_medium, thumbnail_high
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    video["video_id"],
                    video["title"],
                    video["channel_id"],
                    video.get("published_at"),
                    video.get("duration"),
                    video.get("thumbnail_default"),
                    video.get("thumbnail_medium"),
                    video.get("thumbnail_high"),
                ),
            )

    def get_video_by_id(self, video_id):
        """指定された video_id の動画情報を取得します。"""
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM videos WHERE video_id = ?",
                (video_id,),
            ).fetchone()

    @staticmethod
    def _build_video_cache_filter(
        keyword=None,
        search_field="all",
        channel_id=None,
        start_date=None,
        end_date=None,
        channel_ids=None,
    ):
        """Build safe WHERE clauses for video cache searches."""
        clauses = []
        params = []

        if keyword:
            pattern = f"%{keyword}%"
            fields = {
                "all": (
                    "videos.video_id",
                    "videos.title",
                    "videos.channel_id",
                    "channels.channel_title",
                ),
                "video_id": ("videos.video_id",),
                "title": ("videos.title",),
                "channel_title": ("channels.channel_title",),
                "channel_id": ("videos.channel_id",),
            }
            selected_fields = fields.get(search_field, fields["all"])
            clauses.append("(" + " OR ".join(f"{field} LIKE ?" for field in selected_fields) + ")")
            params.extend([pattern] * len(selected_fields))

        if channel_id:
            clauses.append("videos.channel_id = ?")
            params.append(channel_id)

        if channel_ids is not None:
            unique_channel_ids = list(dict.fromkeys(channel_ids))
            if unique_channel_ids:
                placeholders = ", ".join("?" for _ in unique_channel_ids)
                clauses.append(f"videos.channel_id IN ({placeholders})")
                params.extend(unique_channel_ids)
            else:
                clauses.append("1 = 0")

        if start_date:
            clauses.append("date(videos.published_at) >= date(?)")
            params.append(start_date)
        if end_date:
            clauses.append("date(videos.published_at) <= date(?)")
            params.append(end_date)

        return (" WHERE " + " AND ".join(clauses) if clauses else ""), params

    def list_video_details(
        self,
        limit=30,
        offset=0,
        keyword=None,
        search_field="all",
        channel_id=None,
        start_date=None,
        end_date=None,
        sort_by="published_at",
        sort_order="desc",
        channel_ids=None,
    ):
        """動画キャッシュを検索・絞り込み・並び替えして取得する。"""
        where_sql, params = self._build_video_cache_filter(
            keyword=keyword,
            search_field=search_field,
            channel_id=channel_id,
            start_date=start_date,
            end_date=end_date,
            channel_ids=channel_ids,
        )
        sort_columns = {
            "published_at": "videos.published_at",
            "title": "videos.title COLLATE NOCASE",
            "channel_title": "channels.channel_title COLLATE NOCASE",
        }
        order_column = sort_columns.get(sort_by, sort_columns["published_at"])
        order_direction = "ASC" if str(sort_order).lower() == "asc" else "DESC"

        query = f"""
            SELECT
                videos.video_id,
                videos.title,
                videos.channel_id,
                channels.channel_title,
                videos.published_at,
                videos.duration,
                videos.thumbnail_default,
                videos.thumbnail_medium,
                videos.thumbnail_high
            FROM videos
            LEFT JOIN channels ON channels.channel_id = videos.channel_id
            {where_sql}
            ORDER BY {order_column} {order_direction}, videos.video_id ASC
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()

        keys = (
            "video_id", "title", "channel_id", "channel_title", "published_at",
            "duration", "thumbnail_default", "thumbnail_medium", "thumbnail_high",
        )
        return [dict(zip(keys, row)) for row in rows]

    def count_videos(
        self,
        keyword=None,
        search_field="all",
        channel_id=None,
        start_date=None,
        end_date=None,
        channel_ids=None,
    ):
        """検索条件に一致する動画キャッシュ件数を返す。"""
        where_sql, params = self._build_video_cache_filter(
            keyword=keyword,
            search_field=search_field,
            channel_id=channel_id,
            start_date=start_date,
            end_date=end_date,
            channel_ids=channel_ids,
        )
        query = f"""
            SELECT COUNT(*)
            FROM videos
            LEFT JOIN channels ON channels.channel_id = videos.channel_id
            {where_sql}
        """
        with self._connect() as conn:
            return conn.execute(query, params).fetchone()[0]

    def list_channel_ids_by_tag(self, tag):
        """指定タグが登録されたチャンネルIDをチャンネル名順で返す。"""
        if not isinstance(tag, str) or not tag.strip():
            raise ValueError("tag must be a non-empty string")

        target_tag = tag.strip()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT channel_id, tags
                FROM channels
                ORDER BY channel_title COLLATE NOCASE ASC, channel_id ASC
                """
            ).fetchall()

        channel_ids = []
        for channel_id, tags_json in rows:
            if not tags_json:
                continue
            try:
                tags = json.loads(tags_json)
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(tags, list) and target_tag in tags:
                channel_ids.append(channel_id)

        return channel_ids

    def list_tags(self):
        """全チャンネルに登録されているタグを重複なく返す。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT tags FROM channels").fetchall()

        tags = set()
        for (tags_json,) in rows:
            if not tags_json:
                continue
            try:
                channel_tags = json.loads(tags_json)
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(channel_tags, list):
                tags.update(
                    tag.strip()
                    for tag in channel_tags
                    if isinstance(tag, str) and tag.strip()
                )

        return sorted(tags, key=str.casefold)

    def count_channels(self):
        """チャンネルキャッシュの件数を返す。"""
        with self._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM channels").fetchone()[0]

    def list_channels(self):
        """動画キャッシュ検索用のチャンネル一覧を返す。"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT channels.channel_id, channels.channel_title, COUNT(videos.video_id)
                FROM channels
                LEFT JOIN videos ON videos.channel_id = channels.channel_id
                GROUP BY channels.channel_id, channels.channel_title
                HAVING COUNT(videos.video_id) > 0
                ORDER BY channels.channel_title COLLATE NOCASE ASC
                """
            ).fetchall()
        return [
            {"channel_id": row[0], "channel_title": row[1], "video_count": row[2]}
            for row in rows
        ]

    def list_all_channels(self):
        """動画キャッシュの有無にかかわらず、全チャンネルキャッシュを返す。"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    channels.channel_id,
                    channels.channel_title,
                    COUNT(videos.video_id),
                    channels.tags
                FROM channels
                LEFT JOIN videos ON videos.channel_id = channels.channel_id
                GROUP BY channels.channel_id, channels.channel_title, channels.tags
                ORDER BY channels.channel_title COLLATE NOCASE ASC
                """
            ).fetchall()

        return [
            {
                "channel_id": row[0],
                "channel_title": row[1],
                "video_count": row[2],
                "tags": json.loads(row[3]) if row[3] else [],
            }
            for row in rows
        ]

    def get_video_details_by_id(self, video_id):
        """動画情報とチャンネル名を辞書形式で取得する。"""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    videos.video_id,
                    videos.title,
                    videos.channel_id,
                    channels.channel_title,
                    videos.published_at,
                    videos.duration,
                    videos.thumbnail_default,
                    videos.thumbnail_medium,
                    videos.thumbnail_high
                FROM videos
                LEFT JOIN channels
                    ON channels.channel_id = videos.channel_id
                WHERE videos.video_id = ?
                """,
                (video_id,),
            ).fetchone()

        if row is None:
            return None

        return {
            "video_id": row[0],
            "title": row[1],
            "channel_id": row[2],
            "channel_title": row[3],
            "published_at": row[4],
            "duration": row[5],
            "thumbnail_default": row[6],
            "thumbnail_medium": row[7],
            "thumbnail_high": row[8],
        }

    def update_video_duration(self, video_id, duration):
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE videos SET duration = ?
                WHERE video_id = ?
                """,
                (duration, video_id),
            )

    def search_channels_by_title(self, keyword):
        query = """
            SELECT channel_id, channel_title
            FROM channels
            WHERE channel_title LIKE ?
        """
        with self._connect() as conn:
            return conn.execute(query, (f"%{keyword}%",)).fetchall()

    def get_channel_by_id(self, channel_id):
        """後方互換性のため、従来どおり(channel_id, channel_title)を返す。"""
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT channel_id, channel_title
                FROM channels
                WHERE channel_id = ?
                """,
                (channel_id,),
            ).fetchone()

    def get_channel_details_by_id(self, channel_id):
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT channel_id, channel_title,
                       thumbnail_default, thumbnail_medium, thumbnail_high
                FROM channels
                WHERE channel_id = ?
                """,
                (channel_id,),
            ).fetchone()

        if row is None:
            return None

        return {
            "channel_id": row[0],
            "channel_title": row[1],
            "thumbnail_default": row[2],
            "thumbnail_medium": row[3],
            "thumbnail_high": row[4],
        }

    def get_videos_by_channel_and_date(self, channel_id, start_date, end_date):
        """指定チャンネル・指定期間の動画を取得する。end_date は含まない。"""
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT *
                FROM videos
                WHERE channel_id = ?
                  AND published_at >= ?
                  AND published_at < ?
                ORDER BY published_at DESC
                """,
                (channel_id, start_date, end_date),
            ).fetchall()

    def upsert_video(self, video):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO videos (
                    video_id, title, channel_id, published_at, duration,
                    thumbnail_default, thumbnail_medium, thumbnail_high
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    title = excluded.title,
                    channel_id = excluded.channel_id,
                    published_at = excluded.published_at,
                    duration = COALESCE(excluded.duration, videos.duration),
                    thumbnail_default = excluded.thumbnail_default,
                    thumbnail_medium = excluded.thumbnail_medium,
                    thumbnail_high = excluded.thumbnail_high
                """,
                (
                    video["video_id"],
                    video["title"],
                    video["channel_id"],
                    video.get("published_at"),
                    video.get("duration"),
                    video.get("thumbnail_default"),
                    video.get("thumbnail_medium"),
                    video.get("thumbnail_high"),
                ),
            )

    def update_channel_tags(self, channel_id, tags):
        """指定チャンネルのタグを更新する。"""
        tags_json = json.dumps(tags, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE channels
                SET tags = ?
                WHERE channel_id = ?
                """,
                (tags_json, channel_id),
            )

    @staticmethod
    def _normalize_channel_tag(tag):
        """タグを検証し、前後の空白を除去して返す。"""
        if not isinstance(tag, str):
            raise ValueError("タグは文字列で指定してください。")

        normalized = tag.strip()
        if not normalized:
            raise ValueError("タグを空にすることはできません。")

        return normalized

    @staticmethod
    def _get_channel_tags_from_connection(conn, channel_id):
        row = conn.execute(
            "SELECT tags FROM channels WHERE channel_id = ?",
            (channel_id,),
        ).fetchone()

        if row is None:
            raise ValueError(f"チャンネルが存在しません: {channel_id}")

        if row[0] is None:
            return []

        tags = json.loads(row[0])
        if not isinstance(tags, list):
            raise ValueError(f"チャンネルタグのデータ形式が不正です: {channel_id}")

        return tags

    @staticmethod
    def _save_channel_tags(conn, channel_id, tags):
        conn.execute(
            "UPDATE channels SET tags = ? WHERE channel_id = ?",
            (json.dumps(tags, ensure_ascii=False), channel_id),
        )

    def insert_channel_tag(self, channel_id, tag):
        """指定チャンネルにタグを追加する。重複タグは追加しない。"""
        normalized = self._normalize_channel_tag(tag)

        with self._connect() as conn:
            tags = self._get_channel_tags_from_connection(conn, channel_id)
            if normalized in tags:
                raise ValueError(f"タグは既に登録されています: {normalized}")

            tags.append(normalized)
            self._save_channel_tags(conn, channel_id, tags)

        return tags

    def delete_channel_tag(self, channel_id, tag):
        """指定チャンネルからタグを削除する。"""
        normalized = self._normalize_channel_tag(tag)

        with self._connect() as conn:
            tags = self._get_channel_tags_from_connection(conn, channel_id)
            if normalized not in tags:
                raise ValueError(f"削除対象のタグが見つかりません: {normalized}")

            tags.remove(normalized)
            self._save_channel_tags(conn, channel_id, tags)

        return tags

    def update_channel_tag(self, channel_id, old_tag, new_tag):
        """指定チャンネルのタグ名を変更する。"""
        old_normalized = self._normalize_channel_tag(old_tag)
        new_normalized = self._normalize_channel_tag(new_tag)

        with self._connect() as conn:
            tags = self._get_channel_tags_from_connection(conn, channel_id)
            if old_normalized not in tags:
                raise ValueError(f"更新対象のタグが見つかりません: {old_normalized}")

            if old_normalized == new_normalized:
                return tags

            if new_normalized in tags:
                raise ValueError(f"変更先のタグは既に登録されています: {new_normalized}")

            tags[tags.index(old_normalized)] = new_normalized
            self._save_channel_tags(conn, channel_id, tags)

        return tags

    def get_channel_tags(self, channel_id):
        """タグが未設定の場合、またはチャンネルが存在しない場合は空のリストを返す。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT tags FROM channels WHERE channel_id = ?",
                (channel_id,),
            ).fetchone()

        if row is None or row[0] is None:
            return []

        return json.loads(row[0])


    # ------------------------------------------------------------
    # Channel synchronization state
    # ------------------------------------------------------------

    def get_channel_sync_state(self, channel_id):
        """チャンネルのアップロード同期状態を取得する。"""
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT channel_id, uploads_playlist_id,
                       oldest_synced_at, newest_synced_at
                FROM channel_sync_state
                WHERE channel_id = ?
                """,
                (channel_id,),
            ).fetchone()

    def set_channel_sync_state(
        self,
        channel_id,
        uploads_playlist_id=None,
        oldest_synced_at=None,
        newest_synced_at=None,
    ):
        """同期範囲を更新する。None は既存値を保持する。"""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO channel_sync_state (
                    channel_id, uploads_playlist_id,
                    oldest_synced_at, newest_synced_at
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    uploads_playlist_id = COALESCE(
                        excluded.uploads_playlist_id,
                        channel_sync_state.uploads_playlist_id
                    ),
                    oldest_synced_at = COALESCE(
                        excluded.oldest_synced_at,
                        channel_sync_state.oldest_synced_at
                    ),
                    newest_synced_at = COALESCE(
                        excluded.newest_synced_at,
                        channel_sync_state.newest_synced_at
                    )
                """,
                (
                    channel_id,
                    uploads_playlist_id,
                    oldest_synced_at,
                    newest_synced_at,
                ),
            )

    # ------------------------------------------------------------
    # Live archive classification cache
    # ------------------------------------------------------------

    def set_video_broadcast_state(self, video_id, is_live_broadcast, checked_at):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO video_broadcast_state (
                    video_id, is_live_broadcast, checked_at
                )
                VALUES (?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    is_live_broadcast = excluded.is_live_broadcast,
                    checked_at = excluded.checked_at
                """,
                (video_id, int(bool(is_live_broadcast)), checked_at),
            )

    def get_video_broadcast_state(self, video_id):
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT video_id, is_live_broadcast, checked_at
                FROM video_broadcast_state
                WHERE video_id = ?
                """,
                (video_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "video_id": row[0],
            "is_live_broadcast": bool(row[1]),
            "checked_at": row[2],
        }

