from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from busstats.analytics import AnalyticsService, is_comfort_bus
from busstats.charts import render_destination_chart
from busstats.db import Database
from busstats.formatting import (
    format_best_trips,
    format_station_top,
    format_watch_event,
)
from busstats.parser import ParsedBoard, ParsedTrip


def _mk(
    dep_date: str,
    dep_time: str,
    route_id: str,
    destination: str = "ЛУЦЬК",
    bus_model: str = "ЕТАЛОН",
    carrier: str = "АВТО-ЛАЙН",
    status_code: str = "on_sale",
    status_raw: str = "В продаже",
    free_seats: int | None = 30,
    actual_dep_time: str | None = None,
) -> ParsedTrip:
    d_obj = date.fromisoformat(dep_date)
    return ParsedTrip(
        station_id="460280",
        route_id=route_id,
        dep_date=dep_date,
        dep_time=dep_time,
        weekday=d_obj.weekday(),
        arr_time="12:00",
        origin="ЛЬВІВ",
        destination=destination,
        destination_ru=None,
        destination_note=None,
        price=319.0,
        bus_model=bus_model,
        carrier=carrier,
        regularity_pct=100,
        platform="6" if status_code == "at_platform" else None,
        arrived_platform_time="16:40" if status_code == "at_platform" else None,
        status_code=status_code,
        status_raw=status_raw,
        actual_dep_time=actual_dep_time,
        actual_dep_date=dep_date if actual_dep_time else None,
        delay_minutes=0 if actual_dep_time else None,
        free_seats=free_seats,
    )


def test_watch_lifecycle_events(tmp_path: Path) -> None:
    db = Database(tmp_path / "watch.db")

    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-18 14:00", [
            _mk("2026-12-18", "17:00", "2735", bus_model="МЕРСЕДЕС", free_seats=20),
        ]),
        captured_at="2026-12-18T14:00:00+02:00",
    )

    wid = db.add_watch(
        user_id=999,
        station_id="460280",
        dep_date="2026-12-18",
        dep_time="17:00",
        route_id="2735",
        destination="ЛУЦЬК",
        created_at="2026-12-18T14:05:00+02:00",
        low_seats_threshold=5,
    )
    assert wid > 0
    assert len(db.get_user_watches(999)) == 1
    # Nothing triggered yet (20 seats > 5, status on_sale)
    assert db.evaluate_watches_for_station("460280") == []

    # Drops to 4 seats and arrives at platform 6 -> triggers both low_seats and platform ONCE
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-18 16:45", [
            _mk(
                "2026-12-18", "17:00", "2735", bus_model="МЕРСЕДЕС",
                status_code="at_platform", status_raw="На платформе 6 (прибыл 16:40)",
                free_seats=4,
            ),
        ]),
        captured_at="2026-12-18T16:45:00+02:00",
    )
    events = db.evaluate_watches_for_station("460280")
    assert {e["event_type"] for e in events} == {"platform", "low_seats"}
    for ev in events:
        msg = format_watch_event("ЛЬВІВ 2", ev)
        assert "ЛУЦЬК" in msg

    # Second check must NOT re-trigger already sent alerts
    assert db.evaluate_watches_for_station("460280") == []

    # Departs -> triggers departed and deactivates watch
    db.save_board(
        ParsedBoard("460280", "d-1", "2026-12-18 17:10", [
            _mk(
                "2026-12-18", "17:00", "2735", bus_model="МЕРСЕДЕС",
                status_code="departed", status_raw="Отбыл 17:01 18.12.26",
                free_seats=None, actual_dep_time="17:01",
            ),
        ]),
        captured_at="2026-12-18T17:10:00+02:00",
    )
    dep_events = db.evaluate_watches_for_station("460280")
    assert len(dep_events) == 1
    assert dep_events[0]["event_type"] == "departed"
    assert db.get_user_watches(999) == []


def test_best_top_and_charts(tmp_path: Path) -> None:
    db = Database(tmp_path / "best_top.db")
    tz = ZoneInfo("Europe/Kyiv")
    analytics = AnalyticsService(db, "460280", "ЛЬВІВ 2", tz=tz, lookback_days=90)

    assert is_comfort_bus("МЕРСЕДЕС-СПНТ") is True
    assert is_comfort_bus("ІВЕКО") is True
    assert is_comfort_bus("ЕТАЛОН") is False
    assert is_comfort_bus("ПАЗ") is False

    # Seed Friday departed trips across two times (Mercedes + Etalon)
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-11 07:00", [
            _mk("2026-12-11", "10:00", "2054", bus_model="ЕТАЛОН", carrier="АВТО-ЛАЙН", free_seats=30),
            _mk("2026-12-11", "19:00", "2901", bus_model="МЕРСЕДЕС", carrier="АТП-14631", free_seats=35),
        ]),
        captured_at="2026-12-11T07:00:00+02:00",
    )
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-11 09:50", [
            _mk("2026-12-11", "10:00", "2054", bus_model="ЕТАЛОН", carrier="АВТО-ЛАЙН", free_seats=10),
            _mk("2026-12-11", "19:00", "2901", bus_model="МЕРСЕДЕС", carrier="АТП-14631", free_seats=25),
        ]),
        captured_at="2026-12-11T09:50:00+02:00",
    )
    db.save_board(
        ParsedBoard("460280", "d-1", "2026-12-11 19:20", [
            _mk("2026-12-11", "10:00", "2054", bus_model="ЕТАЛОН", carrier="АВТО-ЛАЙН", status_code="departed", status_raw="Отбыл 10:00 11.12.26", free_seats=None, actual_dep_time="10:00"),
            _mk("2026-12-11", "19:00", "2901", bus_model="МЕРСЕДЕС", carrier="АТП-14631", status_code="departed", status_raw="Отбыл 19:00 11.12.26", free_seats=None, actual_dep_time="19:00"),
        ]),
        captured_at="2026-12-11T19:20:00+02:00",
    )

    best = analytics.get_best_trips("ЛУЦЬК", target_date=date(2026, 12, 18))
    assert best.emptiest[0].dep_time == "19:00"  # 10 bought vs 20 bought
    assert len(best.best_buses) == 1
    assert best.best_buses[0].dep_time == "19:00"
    best_html = format_best_trips(best)
    assert "МЕРСЕДЕС" in best_html

    top = analytics.get_station_top(days=30)
    assert len(top.top_destinations) == 1
    assert top.top_destinations[0].total_sold == 30
    assert len(top.peak_hours) == 2
    assert "ЛУЦЬК" in format_station_top(top)

    # Chart heatmap mode (2 filled cells)
    matrix = analytics.get_weekly_matrix("ЛУЦЬК")
    live = analytics.get_live_board("ЛУЦЬК")
    rendered = render_destination_chart(matrix, live)
    assert rendered is not None
    png_bytes, mode = rendered
    assert mode == "heatmap"
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"

    # Chart live-bar fallback mode on a fresh destination with no departed history
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-18 14:00", [
            _mk("2026-12-18", "18:00", "3001", destination="БРОДИ", free_seats=22),
        ]),
        captured_at="2026-12-18T14:00:00+02:00",
    )
    rendered_live = render_destination_chart(
        analytics.get_weekly_matrix("БРОДИ"),
        analytics.get_live_board("БРОДИ"),
    )
    assert rendered_live is not None
    png_live, mode_live = rendered_live
    assert mode_live == "live"
    assert png_live[:8] == b"\x89PNG\r\n\x1a\n"
