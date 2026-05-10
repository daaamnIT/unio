import json
import aiosqlite

DB_PATH = "unio.db"


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id     INTEGER PRIMARY KEY,
                username        TEXT,
                user_type       TEXT,
                display_name    TEXT,
                photo_file_id   TEXT,
                specialization  TEXT,
                sphere          TEXT,
                about           TEXT,
                request         TEXT,
                collab_target   TEXT,
                tags            TEXT DEFAULT '[]',
                collab_formats  TEXT DEFAULT '[]',
                likes_remaining INTEGER DEFAULT 5,
                registered_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                is_active       INTEGER DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS likes (
                from_user_id INTEGER,
                to_user_id   INTEGER,
                created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (from_user_id, to_user_id)
            );

            CREATE TABLE IF NOT EXISTS seen (
                user_id      INTEGER,
                seen_user_id INTEGER,
                PRIMARY KEY (user_id, seen_user_id)
            );

            CREATE TABLE IF NOT EXISTS payments (
                payment_id   TEXT PRIMARY KEY,
                telegram_id  INTEGER NOT NULL,
                likes_amount INTEGER NOT NULL,
                price_rub    INTEGER NOT NULL,
                status       TEXT DEFAULT 'pending',
                created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        await db.commit()


async def get_user(telegram_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def save_user(telegram_id: int, username: str | None, data: dict):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (
                telegram_id, username, user_type, display_name, photo_file_id,
                specialization, sphere, about, request, collab_target,
                tags, collab_formats, likes_remaining
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,5)
            ON CONFLICT(telegram_id) DO UPDATE SET
                username       = excluded.username,
                user_type      = excluded.user_type,
                display_name   = excluded.display_name,
                photo_file_id  = excluded.photo_file_id,
                specialization = excluded.specialization,
                sphere         = excluded.sphere,
                about          = excluded.about,
                request        = excluded.request,
                collab_target  = excluded.collab_target,
                tags           = excluded.tags,
                collab_formats = excluded.collab_formats
            """,
            (
                telegram_id, username,
                data.get("user_type"), data.get("display_name"), data.get("photo_file_id"),
                data.get("specialization"), data.get("sphere"), data.get("about"),
                data.get("request"), data.get("collab_target"),
                json.dumps(data.get("tags", []), ensure_ascii=False),
                json.dumps(data.get("collab_formats", []), ensure_ascii=False),
            ),
        )
        await db.commit()


async def get_next_profile(user_id: int, user_type: str, collab_target: str) -> dict | None:
    """Return a random unseen/unliked profile that is compatible with the user's collab preferences."""
    if collab_target == "creator":
        type_clause = "AND u.user_type = 'creator'"
    elif collab_target == "business":
        type_clause = "AND u.user_type = 'business'"
    else:
        type_clause = ""

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            f"""
            SELECT u.* FROM users u
            WHERE u.telegram_id != ?
              AND u.is_active = 1
              AND u.telegram_id NOT IN (
                    SELECT to_user_id FROM likes WHERE from_user_id = ?
              )
              AND u.telegram_id NOT IN (
                    SELECT seen_user_id FROM seen WHERE user_id = ?
              )
              {type_clause}
              AND (u.collab_target = ? OR u.collab_target = 'both')
            ORDER BY RANDOM()
            LIMIT 1
            """,
            (user_id, user_id, user_id, user_type),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def add_like(from_user_id: int, to_user_id: int) -> bool:
    """Record a like and decrement the counter. Returns True if it's a mutual match."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO likes (from_user_id, to_user_id) VALUES (?,?)",
            (from_user_id, to_user_id),
        )
        await db.execute(
            "UPDATE users SET likes_remaining = MAX(0, likes_remaining - 1) WHERE telegram_id = ?",
            (from_user_id,),
        )
        await db.commit()

        async with db.execute(
            "SELECT 1 FROM likes WHERE from_user_id=? AND to_user_id=?",
            (to_user_id, from_user_id),
        ) as cur:
            mutual = await cur.fetchone()
        return mutual is not None


async def mark_seen(user_id: int, seen_user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO seen (user_id, seen_user_id) VALUES (?,?)",
            (user_id, seen_user_id),
        )
        await db.commit()


async def add_likes(user_id: int, amount: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET likes_remaining = likes_remaining + ? WHERE telegram_id = ?",
            (amount, user_id),
        )
        await db.commit()


async def create_payment_record(payment_id: str, telegram_id: int, likes_amount: int, price_rub: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO payments (payment_id, telegram_id, likes_amount, price_rub) VALUES (?,?,?,?)",
            (payment_id, telegram_id, likes_amount, price_rub),
        )
        await db.commit()


async def get_payment_record(payment_id: str) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM payments WHERE payment_id = ?", (payment_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def mark_payment_succeeded(payment_id: str, telegram_id: int, likes_amount: int) -> bool:
    """Mark payment as succeeded and add likes atomically. Returns True if newly processed."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE payments SET status = 'succeeded' WHERE payment_id = ? AND status = 'pending'",
            (payment_id,),
        )
        if db.total_changes > 0:
            await db.execute(
                "UPDATE users SET likes_remaining = likes_remaining + ? WHERE telegram_id = ?",
                (likes_amount, telegram_id),
            )
            await db.commit()
            return True
        await db.commit()
        return False


async def reset_feed(user_id: int):
    """Delete all likes and seen records for a user (both sent and received). Profile is preserved."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM likes WHERE from_user_id = ? OR to_user_id = ?",
            (user_id, user_id),
        )
        await db.execute(
            "DELETE FROM seen WHERE user_id = ? OR seen_user_id = ?",
            (user_id, user_id),
        )
        await db.commit()
