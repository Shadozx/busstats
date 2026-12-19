from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from busstats.parser import ParsedBoard, ParsedTrip

# Ignore tiny 1.00–1.10 UAH advance-sale / rounding differences on bus.com.ua
MIN_PRICE_CHANGE_UAH = 2.0

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id TEXT NOT NULL,
    route_id TEXT NOT NULL,
    dep_date TEXT NOT NULL,
    dep_time TEXT NOT NULL,
    weekday INTEGER NOT NULL,
    arr_time TEXT,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    destination_ru TEXT,
    destination_note TEXT,
    price REAL,
    bus_model TEXT,
    carrier TEXT,
    regularity_pct INTEGER,
    platform TEXT,
    arrived_platform_time TEXT,
    status_code TEXT NOT NULL,
    status_raw TEXT NOT NULL,
    actual_dep_time TEXT,
    actual_dep_date TEXT,
    delay_minutes INTEGER,
    initial_free_seats INTEGER,
    max_free_seats INTEGER,
    min_free_seats INTEGER,
    last_free_seats INTEGER,
    sold_seats INTEGER,
    on_board_now INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_seats_at TEXT,
    UNIQUE(station_id, dep_date, dep_time, route_id)
);

CREATE INDEX IF NOT EXISTS idx_trips_dest_date
    ON trips(station_id, destination, dep_date, dep_time);

CREATE INDEX IF NOT EXISTS idx_trips_dest_weekday
    ON trips(station_id, destination, weekday, dep_time);

CREATE INDEX IF NOT EXISTS idx_trips_on_board
    ON trips(station_id, on_board_now, dep_date, dep_time);

CREATE TABLE IF NOT EXISTS trip_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    captured_at TEXT NOT NULL,
    source TEXT NOT NULL,
    status_code TEXT NOT NULL,
    status_raw TEXT NOT NULL,
    free_seats INTEGER
);

CREATE INDEX IF NOT EXISTS idx_snapshots_trip_time
    ON trip_snapshots(trip_id, captured_at);

CREATE TABLE IF NOT EXISTS collector_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    source TEXT NOT NULL,
    ok INTEGER NOT NULL,
    board_timestamp TEXT,
    rows_parsed INTEGER NOT NULL DEFAULT 0,
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_started
    ON collector_runs(started_at);

CREATE TABLE IF NOT EXISTS user_preferences (
    user_id INTEGER PRIMARY KEY,
    station_id TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_favorites (
    user_id INTEGER NOT NULL,
    destination TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, destination)
);

CREATE TABLE IF NOT EXISTS trip_watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    station_id TEXT NOT NULL,
    dep_date TEXT NOT NULL,
    dep_time TEXT NOT NULL,
    route_id TEXT NOT NULL,
    destination TEXT NOT NULL,
    low_seats_threshold INTEGER NOT NULL DEFAULT 5,
    notified_low_seats INTEGER NOT NULL DEFAULT 0,
    notified_platform INTEGER NOT NULL DEFAULT 0,
    notified_cancelled INTEGER NOT NULL DEFAULT 0,
    notified_departed INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE(user_id, station_id, dep_date, dep_time, route_id)
);

CREATE INDEX IF NOT EXISTS idx_watches_active
    ON trip_watches(active, station_id, dep_date, dep_time);

CREATE TABLE IF NOT EXISTS price_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id TEXT NOT NULL,
    route_id TEXT NOT NULL,
    destination TEXT NOT NULL,
    carrier TEXT,
    old_price REAL NOT NULL,
    new_price REAL NOT NULL,
    diff REAL NOT NULL,
    dep_date TEXT NOT NULL,
    dep_time TEXT NOT NULL,
    detected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_price_changes_station_time
    ON price_changes(station_id, detected_at);

CREATE TABLE IF NOT EXISTS user_digest (
    user_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    hour INTEGER NOT NULL DEFAULT 7,
    minute INTEGER NOT NULL DEFAULT 30,
    for_tomorrow INTEGER NOT NULL DEFAULT 0,
    last_sent_date TEXT,
    updated_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)
            # Safe migration for existing databases created before station_id was added
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(collector_runs)").fetchall()
            }
            if "station_id" not in cols:
                conn.execute("ALTER TABLE collector_runs ADD COLUMN station_id TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_station_source "
                "ON collector_runs(station_id, source, ok, id)"
            )

    def save_board(self, board: ParsedBoard, captured_at: str) -> tuple[int, int]:
        """Upsert all parsed trips from a board scrape.

        Returns (upserted_trips, snapshots_inserted).
        """
        upserted, snapshots_inserted, _ = self.save_board_with_events(board, captured_at)
        return upserted, snapshots_inserted

    def save_board_with_events(
        self, board: ParsedBoard, captured_at: str
    ) -> tuple[int, int, list[dict]]:
        """Upsert all parsed trips and detect price changes on d0.

        Returns (upserted_trips, snapshots_inserted, price_change_events).
        """
        upserted = 0
        snapshots_inserted = 0
        price_events: list[dict] = []
        mark_on_board = board.source == "d0"

        with self.connection() as conn:
            # Snapshot known prices before updating d0:
            # 1) exact_prices: per (dep_date, dep_time, route_id) -> catches same-trip mid-day changes
            # 2) latest_route_price: per (route_id, destination) -> (max_dep_date, price)
            #    so a newly appearing future dep_date compares forward in time and never ping-pongs
            #    with today's departure on the same d0 board.
            exact_prices: dict[tuple[str, str, str], float] = {}
            latest_route_price: dict[tuple[str, str], tuple[str, float]] = {}
            if mark_on_board:
                trip_dates = sorted({t.dep_date for t in board.trips})
                if trip_dates:
                    placeholders = ",".join("?" for _ in trip_dates)
                    for row in conn.execute(
                        f"""
                        SELECT dep_date, dep_time, route_id, price
                        FROM trips
                        WHERE station_id = ?
                          AND dep_date IN ({placeholders})
                          AND price IS NOT NULL
                        """,
                        (board.station_id, *trip_dates),
                    ).fetchall():
                        exact_prices[(row["dep_date"], row["dep_time"], row["route_id"])] = float(
                            row["price"]
                        )

                for row in conn.execute(
                    """
                    SELECT route_id, destination, dep_date, price
                    FROM trips t1
                    WHERE station_id = ?
                      AND price IS NOT NULL
                      AND id = (
                          SELECT t2.id FROM trips t2
                          WHERE t2.station_id = t1.station_id
                            AND t2.route_id = t1.route_id
                            AND t2.destination = t1.destination
                            AND t2.price IS NOT NULL
                          ORDER BY t2.dep_date DESC, t2.last_seen_at DESC, t2.id DESC
                          LIMIT 1
                      )
                    """,
                    (board.station_id,),
                ).fetchall():
                    latest_route_price[(row["route_id"], row["destination"])] = (
                        str(row["dep_date"]),
                        float(row["price"]),
                    )

                conn.execute(
                    "UPDATE trips SET on_board_now = 0 WHERE station_id = ? AND on_board_now = 1",
                    (board.station_id,),
                )

            seen_price_keys: set[tuple[str, str]] = set()
            for trip in board.trips:
                if mark_on_board and trip.price is not None:
                    exact_key = (trip.dep_date, trip.dep_time, trip.route_id)
                    pkey = (trip.route_id, trip.destination)
                    prev_price: float | None = None
                    if exact_key in exact_prices:
                        prev_price = exact_prices[exact_key]
                    else:
                        latest_info = latest_route_price.get(pkey)
                        if latest_info is not None and latest_info[0] < trip.dep_date:
                            prev_price = latest_info[1]

                    if (
                        prev_price is not None
                        and pkey not in seen_price_keys
                        and abs(trip.price - prev_price) >= MIN_PRICE_CHANGE_UAH
                    ):
                        seen_price_keys.add(pkey)
                        diff = round(trip.price - prev_price, 2)
                        conn.execute(
                            """
                            INSERT INTO price_changes (
                                station_id, route_id, destination, carrier,
                                old_price, new_price, diff, dep_date, dep_time, detected_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                trip.station_id,
                                trip.route_id,
                                trip.destination,
                                trip.carrier,
                                prev_price,
                                trip.price,
                                diff,
                                trip.dep_date,
                                trip.dep_time,
                                captured_at,
                            ),
                        )
                        price_events.append(
                            {
                                "station_id": trip.station_id,
                                "route_id": trip.route_id,
                                "destination": trip.destination,
                                "carrier": trip.carrier,
                                "old_price": prev_price,
                                "new_price": trip.price,
                                "diff": diff,
                                "dep_date": trip.dep_date,
                                "dep_time": trip.dep_time,
                                "detected_at": captured_at,
                            }
                        )
                    exact_prices[exact_key] = trip.price
                    cur_latest = latest_route_price.get(pkey)
                    if cur_latest is None or trip.dep_date >= cur_latest[0]:
                        latest_route_price[pkey] = (trip.dep_date, trip.price)

                snap_added = self._upsert_trip(
                    conn=conn,
                    trip=trip,
                    source=board.source,
                    captured_at=captured_at,
                    mark_on_board=mark_on_board,
                )
                upserted += 1
                if snap_added:
                    snapshots_inserted += 1

        return upserted, snapshots_inserted, price_events

    def _upsert_trip(
        self,
        conn: sqlite3.Connection,
        trip: ParsedTrip,
        source: str,
        captured_at: str,
        mark_on_board: bool,
    ) -> bool:
        existing = conn.execute(
            """
            SELECT id, status_code, status_raw, platform, arrived_platform_time,
                   actual_dep_time, actual_dep_date, delay_minutes,
                   initial_free_seats, max_free_seats, min_free_seats,
                   last_free_seats, sold_seats, last_seats_at, on_board_now
            FROM trips
            WHERE station_id = ? AND dep_date = ? AND dep_time = ? AND route_id = ?
            """,
            (trip.station_id, trip.dep_date, trip.dep_time, trip.route_id),
        ).fetchone()

        if existing is None:
            initial_seats = trip.free_seats
            max_seats = trip.free_seats
            min_seats = trip.free_seats
            last_seats = trip.free_seats
            sold_seats = 0 if trip.free_seats is not None else None
            last_seats_at = captured_at if trip.free_seats is not None else None
            on_board_val = 1 if mark_on_board else 0

            cur = conn.execute(
                """
                INSERT INTO trips (
                    station_id, route_id, dep_date, dep_time, weekday,
                    arr_time, origin, destination, destination_ru, destination_note,
                    price, bus_model, carrier, regularity_pct,
                    platform, arrived_platform_time,
                    status_code, status_raw, actual_dep_time, actual_dep_date, delay_minutes,
                    initial_free_seats, max_free_seats, min_free_seats,
                    last_free_seats, sold_seats, on_board_now,
                    first_seen_at, last_seen_at, last_seats_at
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?
                )
                """,
                (
                    trip.station_id,
                    trip.route_id,
                    trip.dep_date,
                    trip.dep_time,
                    trip.weekday,
                    trip.arr_time,
                    trip.origin,
                    trip.destination,
                    trip.destination_ru,
                    trip.destination_note,
                    trip.price,
                    trip.bus_model,
                    trip.carrier,
                    trip.regularity_pct,
                    trip.platform,
                    trip.arrived_platform_time,
                    trip.status_code,
                    trip.status_raw,
                    trip.actual_dep_time,
                    trip.actual_dep_date,
                    trip.delay_minutes,
                    initial_seats,
                    max_seats,
                    min_seats,
                    last_seats,
                    sold_seats,
                    on_board_val,
                    captured_at,
                    captured_at,
                    last_seats_at,
                ),
            )
            trip_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO trip_snapshots (trip_id, captured_at, source, status_code, status_raw, free_seats)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (trip_id, captured_at, source, trip.status_code, trip.status_raw, trip.free_seats),
            )
            return True

        trip_id = int(existing["id"])
        prev_status_code: str = existing["status_code"]
        prev_status_raw: str = existing["status_raw"]

        # Never downgrade a finalized 'departed' status back to 'on_sale'/'at_platform',
        # and never let a stale d-1 cache downgrade 'at_platform' back to 'on_sale'.
        keep_final_status = (
            prev_status_code == "departed" and trip.status_code in ("on_sale", "at_platform")
        ) or (
            source == "d-1"
            and prev_status_code == "at_platform"
            and trip.status_code == "on_sale"
        )

        new_status_code = prev_status_code if keep_final_status else trip.status_code
        new_status_raw = prev_status_raw if keep_final_status else trip.status_raw
        new_platform = trip.platform or existing["platform"]
        new_arr_plat = trip.arrived_platform_time or existing["arrived_platform_time"]
        new_actual_time = trip.actual_dep_time or existing["actual_dep_time"]
        new_actual_date = trip.actual_dep_date or existing["actual_dep_date"]
        new_delay = trip.delay_minutes if trip.delay_minutes is not None else existing["delay_minutes"]

        initial_seats = existing["initial_free_seats"]
        max_seats = existing["max_free_seats"]
        min_seats = existing["min_free_seats"]
        last_seats = existing["last_free_seats"]
        sold_seats = existing["sold_seats"]
        last_seats_at = existing["last_seats_at"]

        seats_changed = False
        # Only update free_seats from d0 (authoritative live board),
        # or from d-1 if we never recorded seats for this trip before.
        allow_seat_update = (source == "d0") or (last_seats is None)
        if trip.free_seats is not None and allow_seat_update:
            if initial_seats is None:
                initial_seats = trip.free_seats
            max_seats = trip.free_seats if max_seats is None else max(max_seats, trip.free_seats)
            min_seats = trip.free_seats if min_seats is None else min(min_seats, trip.free_seats)
            if last_seats != trip.free_seats:
                seats_changed = True
            last_seats = trip.free_seats
            last_seats_at = captured_at
            sold_seats = max(max_seats - last_seats, 0)

        on_board_val = 1 if mark_on_board else existing["on_board_now"]

        conn.execute(
            """
            UPDATE trips
            SET arr_time = COALESCE(?, arr_time),
                origin = ?,
                destination = ?,
                destination_ru = COALESCE(?, destination_ru),
                destination_note = COALESCE(?, destination_note),
                price = COALESCE(?, price),
                bus_model = COALESCE(?, bus_model),
                carrier = COALESCE(?, carrier),
                regularity_pct = COALESCE(?, regularity_pct),
                platform = ?,
                arrived_platform_time = ?,
                status_code = ?,
                status_raw = ?,
                actual_dep_time = ?,
                actual_dep_date = ?,
                delay_minutes = ?,
                initial_free_seats = ?,
                max_free_seats = ?,
                min_free_seats = ?,
                last_free_seats = ?,
                sold_seats = ?,
                on_board_now = ?,
                last_seen_at = ?,
                last_seats_at = ?
            WHERE id = ?
            """,
            (
                trip.arr_time,
                trip.origin,
                trip.destination,
                trip.destination_ru,
                trip.destination_note,
                trip.price,
                trip.bus_model,
                trip.carrier,
                trip.regularity_pct,
                new_platform,
                new_arr_plat,
                new_status_code,
                new_status_raw,
                new_actual_time,
                new_actual_date,
                new_delay,
                initial_seats,
                max_seats,
                min_seats,
                last_seats,
                sold_seats,
                on_board_val,
                captured_at,
                last_seats_at,
                trip_id,
            ),
        )

        status_changed = not keep_final_status and (new_status_raw != prev_status_raw)
        if seats_changed or status_changed:
            conn.execute(
                """
                INSERT INTO trip_snapshots (trip_id, captured_at, source, status_code, status_raw, free_seats)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (trip_id, captured_at, source, new_status_code, new_status_raw, trip.free_seats),
            )
            return True

        return False

    def record_collector_run(
        self,
        *,
        station_id: str,
        started_at: str,
        finished_at: str,
        source: str,
        ok: bool,
        board_timestamp: str | None = None,
        rows_parsed: int = 0,
        error_message: str | None = None,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO collector_runs (
                    station_id, started_at, finished_at, source, ok, board_timestamp, rows_parsed, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    station_id,
                    started_at,
                    finished_at,
                    source,
                    1 if ok else 0,
                    board_timestamp,
                    rows_parsed,
                    error_message,
                ),
            )

    def get_user_station(self, user_id: int) -> str | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT station_id FROM user_preferences WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            return str(row["station_id"]) if row else None

    def set_user_station(self, user_id: int, station_id: str, updated_at: str) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO user_preferences (user_id, station_id, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    station_id = excluded.station_id,
                    updated_at = excluded.updated_at
                """,
                (user_id, station_id, updated_at),
            )

    def get_user_stations(self, user_id: int) -> list[str]:
        raw = self.get_user_station(user_id)
        if not raw:
            return []
        return [s.strip() for s in raw.split(",") if s.strip()]

    def set_user_stations(self, user_id: int, station_ids: list[str], updated_at: str) -> None:
        cleaned = ",".join(dict.fromkeys(s.strip() for s in station_ids if s.strip()))
        self.set_user_station(user_id, cleaned, updated_at)

    def get_user_favorites(self, user_id: int) -> list[str]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT destination
                FROM user_favorites
                WHERE user_id = ?
                ORDER BY destination ASC
                """,
                (user_id,),
            ).fetchall()
            return [str(r["destination"]) for r in rows]

    def is_favorite(self, user_id: int, destination: str) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM user_favorites WHERE user_id = ? AND destination = ?",
                (user_id, destination),
            ).fetchone()
            return row is not None

    def toggle_favorite(self, user_id: int, destination: str, now_iso: str) -> bool:
        """Toggles favorite destination. Returns True if now favorited, False if removed."""
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT 1 FROM user_favorites WHERE user_id = ? AND destination = ?",
                (user_id, destination),
            ).fetchone()
            if existing:
                conn.execute(
                    "DELETE FROM user_favorites WHERE user_id = ? AND destination = ?",
                    (user_id, destination),
                )
                return False
            conn.execute(
                "INSERT INTO user_favorites (user_id, destination, created_at) VALUES (?, ?, ?)",
                (user_id, destination, now_iso),
            )
            return True

    def create_backup_file(self, dest_path: Path) -> Path:
        """Creates a consistent SQLite snapshot using SQLite's online backup API."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        src = self._connect()
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return dest_path

    def add_watch(
        self,
        *,
        user_id: int,
        station_id: str,
        dep_date: str,
        dep_time: str,
        route_id: str,
        destination: str,
        created_at: str,
        low_seats_threshold: int = 5,
    ) -> int:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO trip_watches (
                    user_id, station_id, dep_date, dep_time, route_id, destination,
                    low_seats_threshold, active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(user_id, station_id, dep_date, dep_time, route_id) DO UPDATE SET
                    active = 1,
                    low_seats_threshold = excluded.low_seats_threshold,
                    notified_low_seats = 0,
                    notified_platform = 0,
                    notified_cancelled = 0,
                    notified_departed = 0,
                    created_at = excluded.created_at
                """,
                (
                    user_id,
                    station_id,
                    dep_date,
                    dep_time,
                    route_id,
                    destination,
                    low_seats_threshold,
                    created_at,
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM trip_watches
                WHERE user_id = ? AND station_id = ? AND dep_date = ? AND dep_time = ? AND route_id = ?
                """,
                (user_id, station_id, dep_date, dep_time, route_id),
            ).fetchone()
            return int(row["id"])

    def get_user_watches(self, user_id: int) -> list[dict]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT w.id, w.user_id, w.station_id, w.dep_date, w.dep_time, w.route_id,
                       w.destination, w.low_seats_threshold, w.created_at,
                       t.last_free_seats, t.sold_seats, t.status_code, t.status_raw, t.bus_model
                FROM trip_watches w
                LEFT JOIN trips t
                  ON t.station_id = w.station_id
                 AND t.dep_date = w.dep_date
                 AND t.dep_time = w.dep_time
                 AND t.route_id = w.route_id
                WHERE w.user_id = ? AND w.active = 1
                ORDER BY w.dep_date ASC, w.dep_time ASC
                """,
                (user_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def deactivate_watch(self, watch_id: int, user_id: int | None = None) -> bool:
        with self.connection() as conn:
            if user_id is not None:
                cur = conn.execute(
                    "UPDATE trip_watches SET active = 0 WHERE id = ? AND user_id = ?",
                    (watch_id, user_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE trip_watches SET active = 0 WHERE id = ?",
                    (watch_id,),
                )
            return cur.rowcount > 0

    def get_users_favoriting(self, destination: str) -> list[int]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT user_id FROM user_favorites WHERE destination = ?",
                (destination,),
            ).fetchall()
            return [int(r["user_id"]) for r in rows]

    def get_user_digest(self, user_id: int) -> dict | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT user_id, enabled, hour, minute, for_tomorrow, last_sent_date, updated_at
                FROM user_digest
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
            return dict(row) if row else None

    def set_user_digest(
        self,
        *,
        user_id: int,
        enabled: bool,
        hour: int,
        minute: int,
        for_tomorrow: bool,
        updated_at: str,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO user_digest (user_id, enabled, hour, minute, for_tomorrow, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    hour = excluded.hour,
                    minute = excluded.minute,
                    for_tomorrow = excluded.for_tomorrow,
                    updated_at = excluded.updated_at
                """,
                (user_id, 1 if enabled else 0, hour, minute, 1 if for_tomorrow else 0, updated_at),
            )

    def get_due_digests(self, current_hour: int, current_minute: int, today_iso: str) -> list[dict]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT user_id, hour, minute, for_tomorrow, last_sent_date
                FROM user_digest
                WHERE enabled = 1
                  AND (last_sent_date IS NULL OR last_sent_date != ?)
                  AND (hour < ? OR (hour = ? AND minute <= ?))
                """,
                (today_iso, current_hour, current_hour, current_minute),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_digest_sent(self, user_id: int, today_iso: str) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE user_digest SET last_sent_date = ? WHERE user_id = ?",
                (today_iso, user_id),
            )

    def evaluate_watches_for_station(self, station_id: str) -> list[dict]:
        """Checks active watches for station_id against latest trip states.

        Marks triggered flags and deactivates finished watches (departed/cancelled).
        Returns list of event dicts: {user_id, watch_id, event_type, trip...}.
        """
        events: list[dict] = []
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT w.id, w.user_id, w.station_id, w.dep_date, w.dep_time, w.route_id,
                       w.destination, w.low_seats_threshold,
                       w.notified_low_seats, w.notified_platform,
                       w.notified_cancelled, w.notified_departed,
                       t.status_code, t.status_raw, t.platform, t.arrived_platform_time,
                       t.last_free_seats, t.sold_seats, t.actual_dep_time, t.delay_minutes,
                       t.bus_model
                FROM trip_watches w
                JOIN trips t
                  ON t.station_id = w.station_id
                 AND t.dep_date = w.dep_date
                 AND t.dep_time = w.dep_time
                 AND t.route_id = w.route_id
                WHERE w.active = 1 AND w.station_id = ?
                """,
                (station_id,),
            ).fetchall()

            for r in rows:
                w = dict(r)
                wid = int(w["id"])
                status = w["status_code"]
                free = w["last_free_seats"]

                if status == "cancelled" and not w["notified_cancelled"]:
                    conn.execute(
                        "UPDATE trip_watches SET notified_cancelled = 1, active = 0 WHERE id = ?",
                        (wid,),
                    )
                    events.append({**w, "event_type": "cancelled"})
                    continue

                if status == "departed" and not w["notified_departed"]:
                    conn.execute(
                        "UPDATE trip_watches SET notified_departed = 1, active = 0 WHERE id = ?",
                        (wid,),
                    )
                    events.append({**w, "event_type": "departed"})
                    continue

                if status == "at_platform" and not w["notified_platform"]:
                    conn.execute(
                        "UPDATE trip_watches SET notified_platform = 1 WHERE id = ?",
                        (wid,),
                    )
                    events.append({**w, "event_type": "platform"})

                if (
                    status in ("on_sale", "at_platform")
                    and free is not None
                    and int(free) <= int(w["low_seats_threshold"])
                    and not w["notified_low_seats"]
                ):
                    conn.execute(
                        "UPDATE trip_watches SET notified_low_seats = 1 WHERE id = ?",
                        (wid,),
                    )
                    events.append({**w, "event_type": "low_seats"})

        return events
