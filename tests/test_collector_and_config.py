from datetime import datetime
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

from busstats.collector import (
    compute_backoff_seconds,
    compute_synced_d0_delay,
    is_in_quiet_hours,
    jittered_seconds,
    seconds_until_quiet_end,
)
from busstats.config import parse_stations
from busstats.db import Database


def test_parse_stations() -> None:
    single = parse_stations("", "460280", "ЛЬВІВ 2")
    assert len(single) == 1
    assert single[0].station_id == "460280"
    assert single[0].station_name == "ЛЬВІВ 2"

    multi = parse_stations("460280:ЛЬВІВ 2, 460100:ЛЬВІВ, 460800:ЛЬВІВ ДВІРЦЕВИЙ", "", "")
    assert [s.station_id for s in multi] == ["460280", "460100", "460800"]
    assert [s.station_name for s in multi] == ["ЛЬВІВ 2", "ЛЬВІВ", "ЛЬВІВ ДВІРЦЕВИЙ"]


def test_jitter_and_backoff_bounds() -> None:
    for _ in range(50):
        val = jittered_seconds(600, 20)
        assert 480.0 <= val <= 720.0

    for _ in range(30):
        b1 = compute_backoff_seconds(1, base_seconds=300, cap_seconds=7200)
        assert 60.0 <= b1 <= 300.0
        b5 = compute_backoff_seconds(5, base_seconds=300, cap_seconds=7200)
        assert 60.0 <= b5 <= 4800.0


def test_quiet_hours() -> None:
    assert is_in_quiet_hours(0, 0, 5) is True
    assert is_in_quiet_hours(4, 0, 5) is True
    assert is_in_quiet_hours(5, 0, 5) is False
    assert is_in_quiet_hours(23, 0, 5) is False
    assert is_in_quiet_hours(23, 23, 5) is True
    assert is_in_quiet_hours(2, 23, 5) is True
    assert is_in_quiet_hours(6, 23, 5) is False
    assert is_in_quiet_hours(2, 5, 5) is False  # disabled

    tz = ZoneInfo("Europe/Kyiv")
    dt = datetime(2026, 12, 19, 1, 30, tzinfo=tz)
    assert seconds_until_quiet_end(dt, 0, 5) == 3.5 * 3600


def test_phase_sync_d0_delay() -> None:
    tz = ZoneInfo("Europe/Kyiv")

    # Board already 10.5 min old when fetched -> triggers short resync (~2..3.5 min)
    d_old, reason_old = compute_synced_d0_delay(
        now=datetime(2026, 12, 18, 16, 32, 30, tzinfo=tz),
        board_timestamp="2026-12-18 16:22",
        prev_board_timestamp="2026-12-18 16:12",
        observed_period_seconds=600.0,
        stale_streak=0,
        base_interval_seconds=600,
        jitter_percent=20,
        in_quiet_hours=False,
    )
    assert 120.0 <= d_old <= 210.0
    assert reason_old.startswith("resync")

    # Board freshly updated 1 min ago -> schedules ~10..12 min ahead
    d_fresh, reason_fresh = compute_synced_d0_delay(
        now=datetime(2026, 12, 18, 16, 34, 0, tzinfo=tz),
        board_timestamp="2026-12-18 16:33",
        prev_board_timestamp="2026-12-18 16:22",
        observed_period_seconds=660.0,
        stale_streak=0,
        base_interval_seconds=600,
        jitter_percent=20,
        in_quiet_hours=False,
    )
    assert 550.0 <= d_fresh <= 760.0
    assert reason_fresh.startswith("synced")

    # Stale board (same timestamp) -> short catchup on streak 1, normal fallback on streak 3
    d_stale1, r1 = compute_synced_d0_delay(
        now=datetime(2026, 12, 18, 16, 44, 0, tzinfo=tz),
        board_timestamp="2026-12-18 16:33",
        prev_board_timestamp="2026-12-18 16:33",
        observed_period_seconds=660.0,
        stale_streak=1,
        base_interval_seconds=600,
        jitter_percent=20,
        in_quiet_hours=False,
    )
    assert 130.0 <= d_stale1 <= 210.0
    assert "stale-catchup" in r1

    d_stale3, r3 = compute_synced_d0_delay(
        now=datetime(2026, 12, 18, 16, 55, 0, tzinfo=tz),
        board_timestamp="2026-12-18 16:33",
        prev_board_timestamp="2026-12-18 16:33",
        observed_period_seconds=660.0,
        stale_streak=3,
        base_interval_seconds=600,
        jitter_percent=20,
        in_quiet_hours=False,
    )
    assert 480.0 <= d_stale3 <= 720.0
    assert r3 == "stale-fallback"


def test_legacy_db_migration_and_user_preferences(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    # Simulate an older collector_runs table without station_id
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE collector_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL,
            source TEXT NOT NULL,
            ok INTEGER NOT NULL,
            board_timestamp TEXT,
            rows_parsed INTEGER NOT NULL DEFAULT 0,
            error_message TEXT
        )
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    db.record_collector_run(
        station_id="460100",
        started_at="2026-12-18T14:00:00+02:00",
        finished_at="2026-12-18T14:00:01+02:00",
        source="d0",
        ok=True,
        board_timestamp="2026-12-18 14:00",
        rows_parsed=100,
    )

    assert db.get_user_station(12345) is None
    db.set_user_station(12345, "460100", "2026-12-18T14:05:00+02:00")
    assert db.get_user_station(12345) == "460100"
    db.set_user_station(12345, "460280", "2026-12-18T14:06:00+02:00")
    assert db.get_user_station(12345) == "460280"
