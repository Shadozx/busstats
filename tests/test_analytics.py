from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from busstats.analytics import AnalyticsService
from busstats.db import Database
from busstats.parser import ParsedBoard, ParsedTrip


def _make_trip(
    dep_date: str,
    dep_time: str,
    route_id: str,
    destination: str = "ЛУЦЬК",
    destination_ru: str | None = None,
    status_code: str = "on_sale",
    status_raw: str = "В продаже",
    free_seats: int | None = 30,
    actual_dep_time: str | None = None,
    delay_minutes: int | None = None,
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
        destination_ru=destination_ru,
        destination_note=None,
        price=319.0,
        bus_model="ЕТАЛОН",
        carrier="АВТО-ЛАЙН",
        regularity_pct=100,
        platform=None,
        arrived_platform_time=None,
        status_code=status_code,
        status_raw=status_raw,
        actual_dep_time=actual_dep_time,
        actual_dep_date=dep_date if actual_dep_time else None,
        delay_minutes=delay_minutes,
        free_seats=free_seats,
    )


def test_seat_tracking_and_analytics(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    tz = ZoneInfo("Europe/Kyiv")
    analytics = AnalyticsService(db, "460280", "ЛЬВІВ 2", tz=tz, lookback_days=90)

    # Week 1 Friday (2026-12-04): starts with 30 seats, drops to 16, then departs (free_seats=None)
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d0",
            board_timestamp="2026-12-04 07:00",
            trips=[
                _make_trip("2026-12-04", "10:00", "2054", free_seats=30),
                _make_trip("2026-12-04", "12:00", "2057", status_code="cancelled", status_raw="Отменён", free_seats=None),
                _make_trip("2026-12-04", "11:00", "579А", destination="РАВА-РУСЬКА", destination_ru="РАВА-РУССКАЯ", free_seats=24),
            ],
        ),
        captured_at="2026-12-04T07:00:00+02:00",
    )
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d0",
            board_timestamp="2026-12-04 09:55",
            trips=[_make_trip("2026-12-04", "10:00", "2054", free_seats=16)],
        ),
        captured_at="2026-12-04T09:55:00+02:00",
    )
    # Departs on d-1 with free_seats=None — must preserve initial=30, last=16, sold=14
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d-1",
            board_timestamp="2026-12-04 10:10",
            trips=[
                _make_trip(
                    "2026-12-04",
                    "10:00",
                    "2054",
                    status_code="departed",
                    status_raw="Отбыл 10:05 04.12.26",
                    free_seats=None,
                    actual_dep_time="10:05",
                    delay_minutes=5,
                )
            ],
        ),
        captured_at="2026-12-04T10:10:00+02:00",
    )

    # Stale d0 scrape must NOT overwrite departed status
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d0",
            board_timestamp="2026-12-04 10:11",
            trips=[_make_trip("2026-12-04", "10:00", "2054", status_code="on_sale", free_seats=16)],
        ),
        captured_at="2026-12-04T10:11:00+02:00",
    )

    # Week 2 Friday (2026-12-11): starts with 30 seats, drops to 10 -> sold=20, departs on time
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d0",
            board_timestamp="2026-12-11 08:00",
            trips=[
                _make_trip("2026-12-11", "10:00", "2054", free_seats=30),
                _make_trip("2026-12-11", "12:00", "2057", free_seats=35),
            ],
        ),
        captured_at="2026-12-11T08:00:00+02:00",
    )
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d0",
            board_timestamp="2026-12-11 09:55",
            trips=[
                _make_trip("2026-12-11", "10:00", "2054", free_seats=10),
                _make_trip("2026-12-11", "12:00", "2057", free_seats=25),
            ],
        ),
        captured_at="2026-12-11T09:55:00+02:00",
    )
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d-1",
            board_timestamp="2026-12-11 12:10",
            trips=[
                _make_trip(
                    "2026-12-11",
                    "10:00",
                    "2054",
                    status_code="departed",
                    status_raw="Отбыл 10:00 11.12.26",
                    free_seats=None,
                    actual_dep_time="10:00",
                    delay_minutes=0,
                ),
                _make_trip(
                    "2026-12-11",
                    "12:00",
                    "2057",
                    status_code="departed",
                    status_raw="Отбыл 12:00 11.12.26",
                    free_seats=None,
                    actual_dep_time="12:00",
                    delay_minutes=0,
                ),
            ],
        ),
        captured_at="2026-12-11T12:10:00+02:00",
    )

    # Current Friday (2026-12-18) live on board
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d0",
            board_timestamp="2026-12-18 09:00",
            trips=[
                _make_trip("2026-12-18", "10:00", "2054", free_seats=28),
            ],
        ),
        captured_at="2026-12-18T09:00:00+02:00",
    )
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d0",
            board_timestamp="2026-12-18 09:30",
            trips=[
                _make_trip("2026-12-18", "10:00", "2054", free_seats=21),
            ],
        ),
        captured_at="2026-12-18T09:30:00+02:00",
    )
    # Stale d-1 overlapping row (e.g. 5 min older cache) must NOT overwrite fresher d0 seat count
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d-1",
            board_timestamp="2026-12-18 09:25",
            trips=[
                _make_trip("2026-12-18", "10:00", "2054", free_seats=25),
            ],
        ),
        captured_at="2026-12-18T09:30:02+02:00",
    )

    # Partial destination search
    found = analytics.list_destinations("рава")
    assert len(found) == 1
    assert found[0].destination == "РАВА-РУСЬКА"

    # Day forecast for Friday 2026-12-18
    forecast = analytics.get_day_forecast("ЛУЦЬК", target_date=date(2026, 12, 18))
    assert len(forecast.slots) == 2

    slot_10 = forecast.slots[0]
    assert slot_10.dep_time == "10:00"
    assert slot_10.avg_sold == 17.0  # (14 + 20) / 2
    assert slot_10.avg_remaining == 13.0  # (16 + 10) / 2
    assert slot_10.cancel_rate_pct == 0.0
    assert slot_10.live_free_seats == 21
    assert slot_10.live_sold_seats == 7  # 28 - 21

    slot_12 = forecast.slots[1]
    assert slot_12.dep_time == "12:00"
    assert slot_12.avg_sold == 10.0
    assert slot_12.cancel_rate_pct == 50.0  # 1 cancelled, 1 departed

    # Live board
    live = analytics.get_live_board("ЛУЦЬК")
    assert len(live.trips) == 1
    assert live.trips[0].sold_seats == 7
    assert live.trips[0].last_free_seats == 21

    # Weekly matrix
    matrix = analytics.get_weekly_matrix("ЛУЦЬК")
    assert matrix.grid["10:00"][4].avg_sold == 17.0
    assert matrix.grid["12:00"][4].avg_sold == 10.0

    # History (covers all 3 Fridays even when tests run on future dates)
    hist = analytics.get_history("ЛУЦЬК", days=60)
    assert len(hist.rows) == 5


def test_late_first_observation_excluded_from_avg_sold(tmp_path: Path) -> None:
    db = Database(tmp_path / "late.db")
    tz = ZoneInfo("Europe/Kyiv")
    analytics = AnalyticsService(db, "460280", "ЛЬВІВ 2", tz=tz, lookback_days=90)

    # First seen only 10 minutes before departure -> must not pollute avg_sold with 0
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d0",
            board_timestamp="2026-12-18 14:18",
            trips=[_make_trip("2026-12-18", "14:28", "2722", free_seats=11)],
        ),
        captured_at="2026-12-18T14:18:00+02:00",
    )
    db.save_board(
        ParsedBoard(
            station_id="460280",
            source="d-1",
            board_timestamp="2026-12-18 14:34",
            trips=[
                _make_trip(
                    "2026-12-18",
                    "14:28",
                    "2722",
                    status_code="departed",
                    status_raw="Отбыл 14:29 18.12.26",
                    free_seats=None,
                    actual_dep_time="14:29",
                    delay_minutes=1,
                )
            ],
        ),
        captured_at="2026-12-18T14:34:00+02:00",
    )

    forecast = analytics.get_day_forecast("ЛУЦЬК", target_date=date(2026, 12, 18))
    assert len(forecast.slots) == 1
    assert forecast.slots[0].avg_sold is None
    assert forecast.slots[0].avg_remaining == 11.0
    assert forecast.slots[0].departed_count == 1

