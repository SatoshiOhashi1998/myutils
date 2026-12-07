"""YouTube comment cache backed by the shared YOUTUBE_DB_PATH SQLite database.

YouTube Data API comment text is retained for at most 30 days. The 24-hour
soft TTL is deliberately shorter; callers may serve stale cached pages while
refreshing them asynchronously.
"""
import os
import sqlite3
from datetime import datetime, timedelta, timezone


CACHE_TTL = timedelta(hours=24)
MAX_RETENTION = timedelta(days=30)


def _now():
    return datetime.now(timezone.utc)


def _iso(value):
    return value.isoformat().replace("+00:00", "Z")


class YouTubeCommentCache:
    def __init__(self, db_path=None):
        self.db_path = db_path or os.getenv("YOUTUBE_DB_PATH", "youtube.db")
        self._init_db()

    def _connect(self):
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _init_db(self):
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS youtube_comment_threads (
                    thread_id TEXT PRIMARY KEY,
                    video_id TEXT NOT NULL,
                    top_level_comment_id TEXT NOT NULL,
                    author_name TEXT,
                    author_channel_id TEXT,
                    author_profile_image_url TEXT,
                    text_display TEXT,
                    text_original TEXT,
                    published_at TEXT,
                    updated_at TEXT,
                    like_count INTEGER NOT NULL DEFAULT 0,
                    total_reply_count INTEGER NOT NULL DEFAULT 0,
                    fetched_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_youtube_comment_threads_video
                    ON youtube_comment_threads(video_id);

                CREATE TABLE IF NOT EXISTS youtube_comments (
                    comment_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    parent_id TEXT,
                    author_name TEXT,
                    author_channel_id TEXT,
                    author_profile_image_url TEXT,
                    text_display TEXT,
                    text_original TEXT,
                    published_at TEXT,
                    updated_at TEXT,
                    like_count INTEGER NOT NULL DEFAULT 0,
                    fetched_at TEXT NOT NULL,
                    FOREIGN KEY(thread_id)
                        REFERENCES youtube_comment_threads(thread_id)
                        ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_youtube_comments_thread
                    ON youtube_comments(thread_id);

                CREATE TABLE IF NOT EXISTS youtube_comment_cache_pages (
                    page_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_id TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    request_page_token TEXT NOT NULL DEFAULT '',
                    next_page_token TEXT,
                    fetched_at TEXT NOT NULL,
                    UNIQUE(video_id, order_type, request_page_token)
                );

                CREATE TABLE IF NOT EXISTS youtube_comment_cache_page_items (
                    page_id INTEGER NOT NULL,
                    thread_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    PRIMARY KEY(page_id, thread_id),
                    FOREIGN KEY(page_id)
                        REFERENCES youtube_comment_cache_pages(page_id)
                        ON DELETE CASCADE,
                    FOREIGN KEY(thread_id)
                        REFERENCES youtube_comment_threads(thread_id)
                        ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_youtube_comment_pages_lookup
                    ON youtube_comment_cache_pages(video_id, order_type);
            """)

    @staticmethod
    def _comment_parts(item):
        snippet = item.get("snippet", {})
        author = snippet.get("authorChannelId", {})
        return {
            "author_name": snippet.get("authorDisplayName"),
            "author_channel_id": author.get("value"),
            "author_profile_image_url": snippet.get("authorProfileImageUrl"),
            "text_display": snippet.get("textDisplay"),
            "text_original": snippet.get("textOriginal"),
            "published_at": snippet.get("publishedAt"),
            "updated_at": snippet.get("updatedAt"),
            "like_count": int(snippet.get("likeCount") or 0),
        }

    def save_page(self, video_id, order_type, request_page_token, response):
        now = _iso(_now())
        request_token = request_page_token or ""
        with self._connect() as conn:
            # Replacing a page also replaces its ordering snapshot.
            old = conn.execute(
                """SELECT page_id FROM youtube_comment_cache_pages
                   WHERE video_id=? AND order_type=? AND request_page_token=?""",
                (video_id, order_type, request_token),
            ).fetchone()
            if old:
                conn.execute(
                    "DELETE FROM youtube_comment_cache_pages WHERE page_id=?",
                    (old["page_id"],),
                )

            cursor = conn.execute(
                """INSERT INTO youtube_comment_cache_pages
                   (video_id, order_type, request_page_token, next_page_token, fetched_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (video_id, order_type, request_token,
                 response.get("nextPageToken"), now),
            )
            page_id = cursor.lastrowid

            for position, thread in enumerate(response.get("items", [])):
                thread_id = thread.get("id")
                thread_snippet = thread.get("snippet", {})
                top = thread_snippet.get("topLevelComment", {})
                comment_id = top.get("id")
                if not thread_id or not comment_id:
                    continue
                parts = self._comment_parts(top)
                conn.execute(
                    """INSERT INTO youtube_comment_threads (
                        thread_id, video_id, top_level_comment_id,
                        author_name, author_channel_id, author_profile_image_url,
                        text_display, text_original, published_at, updated_at,
                        like_count, total_reply_count, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(thread_id) DO UPDATE SET
                        video_id=excluded.video_id,
                        top_level_comment_id=excluded.top_level_comment_id,
                        author_name=excluded.author_name,
                        author_channel_id=excluded.author_channel_id,
                        author_profile_image_url=excluded.author_profile_image_url,
                        text_display=excluded.text_display,
                        text_original=excluded.text_original,
                        published_at=excluded.published_at,
                        updated_at=excluded.updated_at,
                        like_count=excluded.like_count,
                        total_reply_count=excluded.total_reply_count,
                        fetched_at=excluded.fetched_at""",
                    (thread_id, video_id, comment_id, parts["author_name"],
                     parts["author_channel_id"], parts["author_profile_image_url"],
                     parts["text_display"], parts["text_original"],
                     parts["published_at"], parts["updated_at"], parts["like_count"],
                     int(thread_snippet.get("totalReplyCount") or 0), now),
                )
                conn.execute(
                    """INSERT INTO youtube_comment_cache_page_items
                       (page_id, thread_id, position) VALUES (?, ?, ?)""",
                    (page_id, thread_id, position),
                )

                # commentThreads.list may include a small subset of replies.
                for reply in thread.get("replies", {}).get("comments", []):
                    reply_id = reply.get("id")
                    if not reply_id:
                        continue
                    reply_parts = self._comment_parts(reply)
                    parent_id = reply.get("snippet", {}).get("parentId")
                    conn.execute(
                        """INSERT INTO youtube_comments (
                            comment_id, thread_id, parent_id, author_name,
                            author_channel_id, author_profile_image_url,
                            text_display, text_original, published_at, updated_at,
                            like_count, fetched_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(comment_id) DO UPDATE SET
                            thread_id=excluded.thread_id,
                            parent_id=excluded.parent_id,
                            author_name=excluded.author_name,
                            author_channel_id=excluded.author_channel_id,
                            author_profile_image_url=excluded.author_profile_image_url,
                            text_display=excluded.text_display,
                            text_original=excluded.text_original,
                            published_at=excluded.published_at,
                            updated_at=excluded.updated_at,
                            like_count=excluded.like_count,
                            fetched_at=excluded.fetched_at""",
                        (reply_id, thread_id, parent_id, reply_parts["author_name"],
                         reply_parts["author_channel_id"],
                         reply_parts["author_profile_image_url"],
                         reply_parts["text_display"], reply_parts["text_original"],
                         reply_parts["published_at"], reply_parts["updated_at"],
                         reply_parts["like_count"], now),
                    )

    def get_page(self, video_id, order_type, request_page_token=None):
        request_token = request_page_token or ""
        with self._connect() as conn:
            page = conn.execute(
                """SELECT * FROM youtube_comment_cache_pages
                   WHERE video_id=? AND order_type=? AND request_page_token=?""",
                (video_id, order_type, request_token),
            ).fetchone()
            if not page:
                return None

            rows = conn.execute(
                """SELECT t.* FROM youtube_comment_cache_page_items p
                   JOIN youtube_comment_threads t ON t.thread_id=p.thread_id
                   WHERE p.page_id=? ORDER BY p.position ASC""",
                (page["page_id"],),
            ).fetchall()

        fetched_at = datetime.fromisoformat(page["fetched_at"].replace("Z", "+00:00"))
        age = _now() - fetched_at
        if age > MAX_RETENTION:
            self.delete_expired()
            return None

        items = [dict(row) for row in rows]
        for item in items:
            item["source"] = "youtube"
            item["id"] = item["top_level_comment_id"]
        return {
            "items": items,
            "pagination": {
                "next_page_token": page["next_page_token"],
                "has_next_page": bool(page["next_page_token"]),
            },
            "cache": {
                "hit": True,
                "stale": age >= CACHE_TTL,
                "fetched_at": page["fetched_at"],
            },
        }

    def get_replies(self, thread_id):
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM youtube_comments
                   WHERE thread_id=? ORDER BY published_at ASC""",
                (thread_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_expired(self):
        cutoff = _iso(_now() - MAX_RETENTION)
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM youtube_comment_cache_pages WHERE fetched_at < ?",
                (cutoff,),
            )
            conn.execute(
                "DELETE FROM youtube_comment_threads WHERE fetched_at < ?",
                (cutoff,),
            )
            conn.execute(
                "DELETE FROM youtube_comments WHERE fetched_at < ?",
                (cutoff,),
            )
