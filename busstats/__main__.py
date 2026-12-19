from __future__ import annotations

import argparse
import asyncio
import html
import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
import re
import sys
from datetime import datetime

from busstats.analytics import AnalyticsService
from busstats.bot import create_bot_and_dispatcher, register_bot_commands
from busstats.collector import BusCollector
from busstats.config import load_config
from busstats.db import Database
from busstats.formatting import (
    ParsedDaySpec,
    format_best_trips,
    format_buses_report,
    format_collector_status,
    format_day_forecast,
    format_destinations,
    format_history,
    format_live_board,
    format_price_change_alert,
    format_prices_report,
    format_recent_price_changes,
    format_sales_trend,
    format_station_top,
    format_watch_event,
    format_weekly_matrix,
    split_destination_and_day,
    split_destination_and_days_count,
    split_destination_and_time,
)
from busstats.maintenance import run_daily_backup_loop, run_daily_digest_loop


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _setup_logging(log_dir: Path | None = None, retention_days: int = 30) -> None:
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            filename=log_dir / "busstats.log",
            when="midnight",
            interval=1,
            backupCount=retention_days,
            encoding="utf-8",
        )
        file_handler.suffix = "%Y-%m-%d"
        handlers.append(file_handler)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    for handler in handlers:
        handler.setFormatter(fmt)
        root.addHandler(handler)


async def _run_service() -> None:
    config = load_config(require_bot_token=True)
    _setup_logging(log_dir=config.log_dir, retention_days=config.log_retention_days)
    db = Database(config.db_path)
    bot, dp = create_bot_and_dispatcher(config, db)
    await register_bot_commands(bot)

    async def _send_alert(text: str) -> None:
        if config.admin_chat_id is not None:
            await bot.send_message(chat_id=config.admin_chat_id, text=text)

    async def _send_watch_events(station, events: list[dict]) -> None:
        for ev in events:
            try:
                await bot.send_message(
                    chat_id=int(ev["user_id"]),
                    text=format_watch_event(station.station_name, ev),
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "Failed sending watch event to user %s: %s: %s",
                    ev.get("user_id"),
                    type(exc).__name__,
                    exc,
                )

    async def _send_price_changes(station, events: list[dict]) -> None:
        for ev in events:
            # Notify only users who explicitly favorited this destination (all changes
            # are still recorded in DB and visible via /prices).
            recipients = set(db.get_users_favoriting(ev["destination"]))
            if not recipients:
                continue
            text = format_price_change_alert(station.station_name, ev)
            for chat_id in recipients:
                try:
                    await bot.send_message(chat_id=chat_id, text=text)
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "Failed sending price alert to chat %s: %s: %s",
                        chat_id,
                        type(exc).__name__,
                        exc,
                    )

    collector = BusCollector(
        config,
        db,
        on_alert=_send_alert,
        on_watch_events=_send_watch_events,
        on_price_changes=_send_price_changes,
    )

    stop_event = asyncio.Event()
    collector_task = asyncio.create_task(collector.run_forever(stop_event=stop_event))
    backup_task = asyncio.create_task(
        run_daily_backup_loop(bot=bot, config=config, db=db, stop_event=stop_event)
    )
    digest_task = asyncio.create_task(
        run_daily_digest_loop(bot=bot, config=config, db=db, stop_event=stop_event)
    )
    try:
        await dp.start_polling(bot)
    finally:
        stop_event.set()
        for task in (collector_task, backup_task, digest_task):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await bot.session.close()


async def _run_collect_once() -> None:
    config = load_config(require_bot_token=False)
    _setup_logging(log_dir=config.log_dir, retention_days=config.log_retention_days)
    db = Database(config.db_path)
    collector = BusCollector(config, db)
    results = await collector.collect_once()
    for res in results:
        if res.ok:
            print(
                f"[{res.station_id} {res.source}] OK | board={res.board_timestamp} | "
                f"rows={res.rows_parsed} | new_snapshots={res.snapshots_inserted}"
            )
        else:
            print(f"[{res.station_id} {res.source}] ERROR | {res.error}")


def _run_cli_query(cmd: str, rest: list[str], station_id: str | None = None) -> int:
    config = load_config(require_bot_token=False)
    db = Database(config.db_path)
    if station_id and station_id.upper() == "ALL":
        selected = config.stations
        station = config.stations[0]
    else:
        station = config.get_station(station_id)
        selected = (station,)

    analytics = AnalyticsService(
        db=db,
        station_id=station.station_id,
        station_name=station.station_name,
        tz=config.tz,
        lookback_days=config.forecast_lookback_days,
        include_legacy_runs=any(s.station_id == config.stations[0].station_id for s in selected),
        stations=selected,
    )
    today = datetime.now(config.tz).date()
    arg_str = " ".join(rest).strip()

    if cmd == "status":
        print(_strip_html(format_collector_status(analytics.get_collector_status())))
        return 0

    if cmd == "routes":
        items = analytics.list_destinations(arg_str or None)
        print(
            _strip_html(
                format_destinations(items, query=arg_str or None, station_name=analytics.station_name)
            )
        )
        return 0

    if cmd == "now":
        matches = analytics.list_destinations(arg_str)
        if not matches:
            print(f"Не знайдено пункт: {arg_str}")
            return 1
        print(_strip_html(format_live_board(analytics.get_live_board(matches[0].destination))))
        return 0

    if cmd == "day":
        dest_q, spec = split_destination_and_day(arg_str, today)
        if spec is None:
            spec = ParsedDaySpec(target_date=today, weekday=today.weekday())
        matches = analytics.list_destinations(dest_q)
        if not matches:
            print(f"Не знайдено пункт: {dest_q}")
            return 1
        report = analytics.get_day_forecast(
            matches[0].destination,
            target_date=spec.target_date,
            weekday=spec.weekday,
        )
        print(_strip_html(format_day_forecast(report)))
        return 0

    if cmd == "history":
        dest_q, days = split_destination_and_days_count(arg_str, default_days=14)
        matches = analytics.list_destinations(dest_q)
        if not matches:
            print(f"Не знайдено пункт: {dest_q}")
            return 1
        print(_strip_html(format_history(analytics.get_history(matches[0].destination, days=days))))
        return 0

    if cmd == "week":
        matches = analytics.list_destinations(arg_str)
        if not matches:
            print(f"Не знайдено пункт: {arg_str}")
            return 1
        print(_strip_html(format_weekly_matrix(analytics.get_weekly_matrix(matches[0].destination))))
        return 0

    if cmd == "buses":
        matches = analytics.list_destinations(arg_str)
        if not matches:
            print(f"Не знайдено пункт: {arg_str}")
            return 1
        print(_strip_html(format_buses_report(analytics.get_buses_report(matches[0].destination))))
        return 0

    if cmd == "trend":
        dest_q, dep_time = split_destination_and_time(arg_str)
        matches = analytics.list_destinations(dest_q)
        if not matches:
            print(f"Не знайдено пункт: {dest_q}")
            return 1
        print(
            _strip_html(
                format_sales_trend(analytics.get_sales_trend(matches[0].destination, dep_time=dep_time))
            )
        )
        return 0

    if cmd == "best":
        dest_q, spec = split_destination_and_day(arg_str, today)
        if spec is None:
            spec = ParsedDaySpec(target_date=today, weekday=today.weekday())
        matches = analytics.list_destinations(dest_q)
        if not matches:
            print(f"Не знайдено пункт: {dest_q}")
            return 1
        report = analytics.get_best_trips(
            matches[0].destination, target_date=spec.target_date, weekday=spec.weekday
        )
        print(_strip_html(format_best_trips(report)))
        return 0

    if cmd == "top":
        days = int(arg_str) if arg_str.isdigit() else 30
        print(_strip_html(format_station_top(analytics.get_station_top(days=days))))
        return 0

    if cmd == "prices":
        if not arg_str:
            changes = analytics.get_recent_price_changes(days=30)
            print(_strip_html(format_recent_price_changes(changes, analytics.station_name, days=30)))
            return 0
        matches = analytics.list_destinations(arg_str)
        if not matches:
            print(f"Не знайдено пункт: {arg_str}")
            return 1
        print(_strip_html(format_prices_report(analytics.get_prices_report(matches[0].destination))))
        return 0

    return 1


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    _setup_logging()

    parser = argparse.ArgumentParser(
        prog="python -m busstats",
        description="Bus station tablo collector and Telegram forecast bot for bus.com.ua",
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=[
            "run",
            "collect-once",
            "status",
            "routes",
            "now",
            "day",
            "history",
            "week",
            "buses",
            "trend",
            "best",
            "top",
            "prices",
        ],
        help="Action to execute (default: run bot + background collector)",
    )
    parser.add_argument(
        "--station",
        default=None,
        help="Optional station_id or 'ALL' for CLI queries",
    )
    parser.add_argument("args", nargs="*", help="Arguments for query commands")
    parsed = parser.parse_args()

    if parsed.command == "run":
        asyncio.run(_run_service())
    elif parsed.command == "collect-once":
        asyncio.run(_run_collect_once())
    else:
        raise SystemExit(_run_cli_query(parsed.command, parsed.args, station_id=parsed.station))


if __name__ == "__main__":
    main()
