from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from busstats.analytics import AnalyticsService
from busstats.db import Database
from busstats.formatting import (
    format_digest,
    format_live_board,
    format_price_change_alert,
    format_prices_report,
)
from busstats.parser import ParsedBoard, ParsedTrip


def _mk(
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


def test_sellout_risk_price_changes_and_digest(tmp_path: Path) -> None:
    db = Database(tmp_path / "risk_prices.db")
    tz = ZoneInfo("Europe/Kyiv")
    analytics = AnalyticsService(db, "460280", "ЛЬВІВ 2", tz=tz, lookback_days=90)

    # Use most recent Friday so price_changes stay within build_digest()'s 7-day window
    today = date.today()
    cur_fri = today - timedelta(days=(today.weekday() - 4) % 7)
    prev_fri = cur_fri - timedelta(days=7)
    pf = prev_fri.isoformat()
    cf = cur_fri.isoformat()
    pf_short = prev_fri.strftime("%d.%m.%y")

    # Historical Friday: 17:00 sold 25 tickets (30 -> 5), price 319
    db.save_board_with_events(
        ParsedBoard("460280", "d0", f"{pf} 08:00", [
            _mk(pf, "17:00", "2735", bus_model="МЕРСЕДЕС", price=319.0, free_seats=30),
            _mk(pf, "18:00", "2742", bus_model="ЕТАЛОН", price=319.0, free_seats=30),
        ]),
        captured_at=f"{pf}T08:00:00+02:00",
    )
    db.save_board_with_events(
        ParsedBoard("460280", "d0", f"{pf} 16:50", [
            _mk(pf, "17:00", "2735", bus_model="МЕРСЕДЕС", price=319.0, free_seats=5),
            _mk(pf, "18:00", "2742", bus_model="ЕТАЛОН", price=319.0, free_seats=25),
        ]),
        captured_at=f"{pf}T16:50:00+02:00",
    )
    db.save_board_with_events(
        ParsedBoard("460280", "d-1", f"{pf} 18:20", [
            _mk(pf, "17:00", "2735", bus_model="МЕРСЕДЕС", price=319.0, status_code="departed", status_raw=f"Отбыл 17:00 {pf_short}", free_seats=None, actual_dep_time="17:00"),
            _mk(pf, "18:00", "2742", bus_model="ЕТАЛОН", price=319.0, status_code="departed", status_raw=f"Отбыл 18:00 {pf_short}", free_seats=None, actual_dep_time="18:00"),
        ]),
        captured_at=f"{pf}T18:20:00+02:00",
    )

    # Next Friday: carrier raises ONLY 17:00 price 319 -> 340, leaves 18:00 at 319!
    # Also 17:00 currently has 12 free seats (sold 3 so far -> expected +22 more -> high sellout risk!)
    # While 18:00 has 28 free seats (expected +5 more -> low sellout risk!)
    _, _, price_events = db.save_board_with_events(
        ParsedBoard("460280", "d0", f"{cf} 15:00", [
            _mk(cf, "17:00", "2735", bus_model="МЕРСЕДЕС", price=340.0, free_seats=15),
            _mk(cf, "18:00", "2742", bus_model="ЕТАЛОН", price=319.0, free_seats=28),
        ]),
        captured_at=f"{cf}T15:00:00+02:00",
    )
    assert len(price_events) == 1
    assert price_events[0]["route_id"] == "2735"
    assert price_events[0]["old_price"] == 319.0
    assert price_events[0]["new_price"] == 340.0
    assert price_events[0]["diff"] == 21.0
    alert_text = format_price_change_alert("ЛЬВІВ 2", price_events[0])
    assert "Подорожчання" in alert_text and "340.00" in alert_text

    # Re-saving same price must NOT duplicate price_change
    _, _, price_events2 = db.save_board_with_events(
        ParsedBoard("460280", "d0", f"{cf} 15:30", [
            _mk(cf, "17:00", "2735", bus_model="МЕРСЕДЕС", price=340.0, free_seats=12),
            _mk(cf, "18:00", "2742", bus_model="ЕТАЛОН", price=319.0, free_seats=28),
        ]),
        captured_at=f"{cf}T15:30:00+02:00",
    )
    assert price_events2 == []

    # Check live board sellout risk
    live = analytics.get_live_board("ЛУЦЬК")
    t17 = [t for t in live.trips if t.dep_time == "17:00"][0]
    t18 = [t for t in live.trips if t.dep_time == "18:00"][0]
    assert t17.sellout_risk == "high"
    assert t18.sellout_risk == "low"
    live_html = format_live_board(live)
    assert "ризик розпродажу" in live_html
    assert "місць має вистачити" in live_html

    # Check prices report
    prices = analytics.get_prices_report("ЛУЦЬК")
    assert prices.min_price == 319.0
    assert prices.max_price == 340.0
    assert len(prices.changes) == 1
    prices_html = format_prices_report(prices)
    assert "319.00" in prices_html and "340.00" in prices_html

    # Check digest settings + due query + report formatting
    db.toggle_favorite(77, "ЛУЦЬК", f"{cf}T15:00:00+02:00")
    assert db.get_users_favoriting("ЛУЦЬК") == [77]
    db.set_user_digest(
        user_id=77, enabled=True, hour=7, minute=30, for_tomorrow=False, updated_at=f"{cf}T15:00:00+02:00"
    )
    assert len(db.get_due_digests(7, 35, cf)) == 1
    assert len(db.get_due_digests(7, 25, cf)) == 0
    db.mark_digest_sent(77, cf)
    assert len(db.get_due_digests(8, 0, cf)) == 0

    digest = analytics.build_digest(["ЛУЦЬК"], target_date=cur_fri)
    digest_html = format_digest(digest)
    assert "МЕРСЕДЕС" in digest_html
    assert "Зміна ціни" in digest_html


def test_price_change_ignores_1uah_advance_fee_and_today_tomorrow_overlap(tmp_path: Path) -> None:
    db = Database(tmp_path / "no_pingpong.db")

    # Initial poll: today (18.12) = 283 UAH, tomorrow (19.12) = 284 UAH (advance sale +1 UAH)
    _, _, ev1 = db.save_board_with_events(
        ParsedBoard("460280", "d0", "2026-12-18 19:20", [
            _mk("2026-12-18", "20:30", "574Г", destination="РАВА-РУСЬКА", price=283.0),
            _mk("2026-12-19", "20:30", "574Г", destination="РАВА-РУСЬКА", price=284.0),
            _mk("2026-12-18", "19:40", "1425", destination="МОКРОТИН", price=130.0),
            _mk("2026-12-19", "19:40", "1425", destination="МОКРОТИН", price=131.1),
        ]),
        captured_at="2026-12-18T19:20:00+02:00",
    )
    assert ev1 == []

    # Second poll with exact same prices: must NOT ping-pong 284 -> 283 or 131.1 -> 130
    _, _, ev2 = db.save_board_with_events(
        ParsedBoard("460280", "d0", "2026-12-18 19:30", [
            _mk("2026-12-18", "20:30", "574Г", destination="РАВА-РУСЬКА", price=283.0),
            _mk("2026-12-19", "20:30", "574Г", destination="РАВА-РУСЬКА", price=284.0),
            _mk("2026-12-18", "19:40", "1425", destination="МОКРОТИН", price=130.0),
            _mk("2026-12-19", "19:40", "1425", destination="МОКРОТИН", price=131.1),
        ]),
        captured_at="2026-12-18T19:30:00+02:00",
    )
    assert ev2 == []

    # Real fare hike (+17 UAH) on 19.12 triggers once, then stays silent on next poll
    _, _, ev3 = db.save_board_with_events(
        ParsedBoard("460280", "d0", "2026-12-18 19:40", [
            _mk("2026-12-18", "20:30", "574Г", destination="РАВА-РУСЬКА", price=283.0),
            _mk("2026-12-19", "20:30", "574Г", destination="РАВА-РУСЬКА", price=301.0),
        ]),
        captured_at="2026-12-18T19:40:00+02:00",
    )
    assert len(ev3) == 1
    assert ev3[0]["old_price"] == 284.0
    assert ev3[0]["new_price"] == 301.0

    _, _, ev4 = db.save_board_with_events(
        ParsedBoard("460280", "d0", "2026-12-18 19:50", [
            _mk("2026-12-18", "20:30", "574Г", destination="РАВА-РУСЬКА", price=283.0),
            _mk("2026-12-19", "20:30", "574Г", destination="РАВА-РУСЬКА", price=301.0),
        ]),
        captured_at="2026-12-18T19:50:00+02:00",
    )
    assert ev4 == []
