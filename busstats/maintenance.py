from __future__ import annotations

import asyncio
import gzip
import logging
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot
from aiogram.types import BufferedInputFile

from busstats.analytics import AnalyticsService
from busstats.config import Config
from busstats.db import Database
from busstats.formatting import format_digest, split_telegram_message

logger = logging.getLogger(__name__)


def build_gzipped_db_backup(db: Database, now: datetime) -> tuple[str, bytes, int]:
    """Creates an online SQLite backup and compresses it with gzip.

    Returns (filename, gzip_bytes, raw_db_size_bytes).
    """
    filename = f"busstats-{now.strftime('%Y-%m-%d_%H%M')}.db.gz"
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "backup.db"
        db.create_backup_file(tmp_db)
        raw_bytes = tmp_db.read_bytes()
    gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
    return filename, gz_bytes, len(raw_bytes)


def seconds_until_next_backup(now: datetime, backup_hour: int, backup_minute: int = 30) -> float:
    target = now.replace(hour=backup_hour, minute=backup_minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(1.0, (target - now).total_seconds())


async def send_db_backup_to_chat(bot: Bot, chat_id: int, db: Database, now: datetime) -> None:
    filename, gz_bytes, raw_size = await asyncio.to_thread(build_gzipped_db_backup, db, now)
    raw_kb = raw_size / 1024.0
    gz_kb = len(gz_bytes) / 1024.0
    caption = (
        f"💾 <b>Бекап бази BusStats</b> ({now.strftime('%d.%m.%Y %H:%M')})\n"
        f"Розмір: {gz_kb:.1f} КБ (архів) / {raw_kb:.1f} КБ (SQLite)"
    )
    doc = BufferedInputFile(gz_bytes, filename=filename)
    await bot.send_document(chat_id=chat_id, document=doc, caption=caption)
    logger.info("Sent DB backup %s (%.1f KB) to chat_id=%s", filename, gz_kb, chat_id)


async def run_daily_backup_loop(
    bot: Bot,
    config: Config,
    db: Database,
    stop_event: asyncio.Event | None = None,
) -> None:
    if config.admin_chat_id is None or config.backup_hour < 0:
        logger.info(
            "Daily Telegram backup disabled (admin_chat_id=%s, backup_hour=%s)",
            config.admin_chat_id,
            config.backup_hour,
        )
        return

    logger.info(
        "Daily Telegram backup scheduled at %02d:30 (%s) -> chat_id=%s",
        config.backup_hour,
        config.timezone_name,
        config.admin_chat_id,
    )

    while True:
        now = datetime.now(config.tz)
        wait_sec = seconds_until_next_backup(now, config.backup_hour, backup_minute=30)
        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=wait_sec)
                logger.info("Backup loop stop requested; exiting.")
                return
            except TimeoutError:
                pass
        else:
            await asyncio.sleep(wait_sec)

        try:
            await send_db_backup_to_chat(bot, config.admin_chat_id, db, datetime.now(config.tz))
        except Exception as exc:
            logger.warning("Failed sending scheduled DB backup: %s: %s", type(exc).__name__, exc)
            # Avoid tight loop if send failed
            await asyncio.sleep(60)


async def run_daily_digest_loop(
    bot: Bot,
    config: Config,
    db: Database,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Checks once a minute if any user has a due daily favorites digest."""
    stations_by_id = {s.station_id: s for s in config.stations}
    primary_id = config.stations[0].station_id

    while True:
        try:
            now = datetime.now(config.tz)
            today_iso = now.date().isoformat()
            due = db.get_due_digests(now.hour, now.minute, today_iso)

            for item in due:
                uid = int(item["user_id"])
                favs = db.get_user_favorites(uid)
                if not favs:
                    db.mark_digest_sent(uid, today_iso)
                    continue

                saved_ids = db.get_user_stations(uid)
                if not saved_ids:
                    selected = (config.stations[0],)
                elif "ALL" in saved_ids:
                    selected = config.stations
                else:
                    valid = [stations_by_id[sid] for sid in saved_ids if sid in stations_by_id]
                    selected = tuple(valid) if valid else (config.stations[0],)

                analytics = AnalyticsService(
                    db=db,
                    station_id=selected[0].station_id,
                    station_name=selected[0].station_name,
                    tz=config.tz,
                    lookback_days=config.forecast_lookback_days,
                    include_legacy_runs=any(s.station_id == primary_id for s in selected),
                    stations=selected,
                )
                target_date = now.date() + timedelta(days=1 if item["for_tomorrow"] else 0)
                report = analytics.build_digest(favs, target_date=target_date)
                text = format_digest(report)
                for chunk in split_telegram_message(text):
                    await bot.send_message(chat_id=uid, text=chunk)
                db.mark_digest_sent(uid, today_iso)
                logger.info("Sent scheduled daily digest to user %s (%d favorites)", uid, len(favs))
        except Exception as exc:
            logger.warning("Digest loop check failed: %s: %s", type(exc).__name__, exc)

        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=60.0)
                logger.info("Digest loop stop requested; exiting.")
                return
            except TimeoutError:
                continue
        else:
            await asyncio.sleep(60.0)
