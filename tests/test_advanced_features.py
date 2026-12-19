import gzip
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from busstats.analytics import AnalyticsService
from busstats.config import StationConfig
from busstats.db import Database
from busstats.formatting import (
    format_buses_report,
    format_day_forecast,
    format_sales_trend,
    split_destination_and_time,
)
from busstats.maintenance import build_gzipped_db_backup, seconds_until_next_backup
from busstats.parser import ParsedBoard, ParsedTrip


def _trip(
    station_id: str,
    dep_date: str,
    dep_time: str,
    route_id: str,
    destination: str = "ЛУЦЬК",
    bus_model: str = "ЕТАЛОН",
    carrier: str = "АВТО-ЛАЙН",
    price: float = 319.0,
    status_code: str = "on_sale",
    status_raw: str = "В продаже",
    free_seats: int | None = 30,
    actual_dep_time: str | None = None,
) -> ParsedTrip:
    d_obj = date.fromisoformat(dep_date)
    return ParsedTrip(
        station_id=station_id,
        route_id=route_id,
        dep_date=dep_date,
        dep_time=dep_time,
        weekday=d_obj.weekday(),
        arr_time="12:00",
        origin="ЛЬВІВ",
        destination=destination,
        destination_ru=None,
        destination_note=None,
        price=price,
        bus_model=bus_model,
        carrier=carrier,
        regularity_pct=100,
        platform=None,
        arrived_platform_time=None,
        status_code=status_code,
        status_raw=status_raw,
        actual_dep_time=actual_dep_time,
        actual_dep_date=dep_date if actual_dep_time else None,
        delay_minutes=0 if actual_dep_time else None,
        free_seats=free_seats,
    )


def test_buses_trend_csv_minmax_multistation_favorites_and_backup(tmp_path: Path) -> None:
    db = Database(tmp_path / "full.db")
    tz = ZoneInfo("Europe/Kyiv")

    # Station 460280: 10:00 Mercedes with snapshots across lead times -> 20 sold out of 30
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-11 02:00", [
            _trip("460280", "2026-12-11", "10:00", "2054", bus_model="МЕРСЕДЕС", free_seats=30),
        ]),
        captured_at="2026-12-11T02:00:00+02:00",  # 8h before (>6h) -> 0 bought
    )
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-11 08:00", [
            _trip("460280", "2026-12-11", "10:00", "2054", bus_model="МЕРСЕДЕС", free_seats=22),
        ]),
        captured_at="2026-12-11T08:00:00+02:00",  # 2h before (1-3h) -> 8 bought
    )
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-11 09:45", [
            _trip("460280", "2026-12-11", "10:00", "2054", bus_model="МЕРСЕДЕС", free_seats=10),
        ]),
        captured_at="2026-12-11T09:45:00+02:00",  # 15m before (<30m) -> 20 bought
    )
    db.save_board(
        ParsedBoard("460280", "d-1", "2026-12-11 10:15", [
            _trip(
                "460280", "2026-12-11", "10:00", "2054", bus_model="МЕРСЕДЕС",
                status_code="departed", status_raw="Отбыл 10:00 11.12.26",
                free_seats=None, actual_dep_time="10:00",
            ),
        ]),
        captured_at="2026-12-11T10:15:00+02:00",
    )

    # Week earlier same slot with Etalon -> 10 sold out of 30
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-04 06:00", [
            _trip("460280", "2026-12-04", "10:00", "2054", bus_model="ЕТАЛОН", free_seats=30),
        ]),
        captured_at="2026-12-04T06:00:00+02:00",
    )
    db.save_board(
        ParsedBoard("460280", "d0", "2026-12-04 09:50", [
            _trip("460280", "2026-12-04", "10:00", "2054", bus_model="ЕТАЛОН", free_seats=20),
        ]),
        captured_at="2026-12-04T09:50:00+02:00",
    )
    db.save_board(
        ParsedBoard("460280", "d-1", "2026-12-04 10:15", [
            _trip(
                "460280", "2026-12-04", "10:00", "2054", bus_model="ЕТАЛОН",
                status_code="departed", status_raw="Отбыл 10:00 04.12.26",
                free_seats=None, actual_dep_time="10:00",
            ),
        ]),
        captured_at="2026-12-04T10:15:00+02:00",
    )

    # Second station 460100 also serving ЛУЦЬК at 11:00
    db.save_board(
        ParsedBoard("460100", "d0", "2026-12-18 08:00", [
            _trip("460100", "2026-12-18", "11:00", "901", bus_model="ІВЕКО", free_seats=25),
        ]),
        captured_at="2026-12-18T08:00:00+02:00",
    )

    # Multi-station analytics
    stations = (
        StationConfig("460280", "ЛЬВІВ 2"),
        StationConfig("460100", "ЛЬВІВ"),
    )
    multi = AnalyticsService(db, "460280", "ЛЬВІВ 2", tz=tz, lookback_days=90, stations=stations)
    assert multi.is_multi_station is True

    # Day forecast checks min/max, fill_rate, bus_models, and both stations
    forecast = multi.get_day_forecast("ЛУЦЬК", target_date=date(2026, 12, 18))
    assert len(forecast.slots) == 2
    slot_10 = forecast.slots[0]
    assert slot_10.avg_sold == 15.0
    assert slot_10.min_sold == 10
    assert slot_10.max_sold == 20
    assert slot_10.fill_rate_pct == pytest.approx(50.0)  # (10/30 + 20/30)/2 * 100
    assert set(slot_10.bus_models) == {"МЕРСЕДЕС", "ЕТАЛОН"}
    forecast_html = format_day_forecast(forecast)
    assert "[ЛЬВІВ 2]" in forecast_html
    assert "[ЛЬВІВ]" in forecast_html
    assert "10–20, 50%" in forecast_html

    # Buses report
    buses = multi.get_buses_report("ЛУЦЬК")
    assert len(buses.models) == 3
    buses_html = format_buses_report(buses)
    assert "МЕРСЕДЕС" in buses_html
    assert "ІВЕКО" in buses_html

    # Sales trend
    trend = multi.get_sales_trend("ЛУЦЬК", dep_time="10:00")
    assert trend.trips_analyzed == 2
    assert trend.avg_final_sold == 15.0
    trend_html = format_sales_trend(trend)
    assert "10:00" in trend_html
    assert "Динаміка викупу" in trend_html

    # CSV export
    csv_bytes, count = multi.export_csv("ЛУЦЬК", days=30)
    assert count == 3
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "МЕРСЕДЕС" in csv_text
    assert "6380.00" in csv_text  # 319 * 20

    # Favorites + multi-station prefs
    assert db.toggle_favorite(42, "ЛУЦЬК", "2026-12-18T12:00:00+02:00") is True
    assert db.is_favorite(42, "ЛУЦЬК") is True
    assert db.get_user_favorites(42) == ["ЛУЦЬК"]
    assert db.toggle_favorite(42, "ЛУЦЬК", "2026-12-18T12:01:00+02:00") is False
    assert db.get_user_favorites(42) == []

    db.set_user_stations(42, ["460280", "460100"], "2026-12-18T12:02:00+02:00")
    assert db.get_user_stations(42) == ["460280", "460100"]

    # Gzipped DB backup
    now = datetime(2026, 12, 18, 15, 25, tzinfo=tz)
    fname, gz_bytes, raw_size = build_gzipped_db_backup(db, now)
    assert fname.endswith(".db.gz")
    assert raw_size > 0
    assert len(gzip.decompress(gz_bytes)) == raw_size
    assert seconds_until_next_backup(datetime(2026, 12, 18, 3, 0, tzinfo=tz), 4, 30) == 5400.0

    # Time split helper
    assert split_destination_and_time("Луцьк 17:00") == ("Луцьк", "17:00")
    assert split_destination_and_time("Старий Добротвір") == ("Старий Добротвір", None)
