from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import random
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx

from busstats.config import Config, StationConfig
from busstats.db import Database
from busstats.parser import decode_bus_html, parse_tablo_html

logger = logging.getLogger(__name__)

BASE_URL = "http://bus.com.ua/cgi-bin/tablo.pl"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class SourceCollectResult:
    station_id: str
    source: str
    ok: bool
    board_timestamp: str | None
    rows_parsed: int
    snapshots_inserted: int
    status_code: int | None = None
    error: str | None = None


def jittered_seconds(base_seconds: float, jitter_percent: int) -> float:
    if jitter_percent <= 0:
        return float(base_seconds)
    spread = base_seconds * (jitter_percent / 100.0)
    return max(1.0, random.uniform(base_seconds - spread, base_seconds + spread))


def compute_backoff_seconds(
    consecutive_errors: int,
    base_seconds: int = 300,
    cap_seconds: int = 7200,
) -> float:
    """Standard AWS-style full-jitter exponential backoff for transient errors."""
    if consecutive_errors <= 0:
        return 0.0
    upper = min(cap_seconds, base_seconds * (2 ** (consecutive_errors - 1)))
    lower = min(60.0, upper)
    return random.uniform(lower, float(upper))


def parse_board_ts(board_timestamp: str | None, tz) -> datetime | None:
    if not board_timestamp:
        return None
    try:
        return datetime.strptime(board_timestamp, "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except ValueError:
        return None


def compute_synced_d0_delay(
    *,
    now: datetime,
    board_timestamp: str | None,
    prev_board_timestamp: str | None,
    observed_period_seconds: float | None,
    stale_streak: int,
    base_interval_seconds: int,
    jitter_percent: int,
    in_quiet_hours: bool,
) -> tuple[float, str]:
    """Computes next d0 poll delay synced to bus.com.ua's server-side cache refresh.

    Returns (delay_seconds, reason_label).
    """
    if in_quiet_hours or not board_timestamp:
        return jittered_seconds(base_interval_seconds, jitter_percent), "normal"

    # Case 1: Site returned the exact same cached timestamp as last time
    if prev_board_timestamp is not None and board_timestamp == prev_board_timestamp:
        if stale_streak <= 2:
            # Short catch-up probe (~2.2..3.5 min) to catch the impending refresh
            return random.uniform(130.0, 210.0), f"stale-catchup#{stale_streak}"
        # Station seems frozen/quiet for a while -> back to normal polite interval
        return jittered_seconds(base_interval_seconds, jitter_percent), "stale-fallback"

    # Case 2: Fresh board_timestamp received -> align next check shortly after next expected refresh
    board_dt = parse_board_ts(board_timestamp, now.tzinfo)
    if board_dt is None:
        return jittered_seconds(base_interval_seconds, jitter_percent), "normal"

    board_age = (now - board_dt).total_seconds()
    # Ignore nonsensical clock skew (future or >45 min old)
    if board_age < -60 or board_age > 2700:
        return jittered_seconds(base_interval_seconds, jitter_percent), "normal"

    target_period = float(base_interval_seconds)
    if observed_period_seconds is not None:
        # Blend observed site refresh cadence (clamped 7..18 min) with configured base
        clamped_obs = max(420.0, min(1080.0, observed_period_seconds))
        target_period = 0.6 * clamped_obs + 0.4 * float(base_interval_seconds)

    # Aim ~1..2.5 min AFTER the site's next expected refresh so we get fresh data right away
    buffer_sec = random.uniform(65.0, 150.0)
    remaining = (target_period - max(0.0, board_age)) + buffer_sec

    if remaining < 120.0:
        # Current board was already old when we fetched it -> re-check soon (~2..3.5 min) to re-sync
        return random.uniform(120.0, 210.0), f"resync(age={board_age / 60.0:.1f}m)"

    max_delay = base_interval_seconds * (1.0 + max(jitter_percent, 25) / 100.0)
    return min(remaining, max_delay), f"synced(age={board_age / 60.0:.1f}m)"


def is_in_quiet_hours(hour: int, start_hour: int, end_hour: int) -> bool:
    if start_hour == end_hour:
        return False
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    # Wraps across midnight, e.g. 23..5
    return hour >= start_hour or hour < end_hour


def seconds_until_quiet_end(now: datetime, start_hour: int, end_hour: int) -> float:
    if not is_in_quiet_hours(now.hour, start_hour, end_hour):
        return 0.0
    wake = now.replace(hour=end_hour, minute=0, second=0, microsecond=0)
    if wake <= now:
        wake += timedelta(days=1)
    return max(0.0, (wake - now).total_seconds())


class BusCollector:
    def __init__(
        self,
        config: Config,
        db: Database,
        on_alert: Callable[[str], Awaitable[None]] | None = None,
        on_watch_events: Callable[[StationConfig, list[dict]], Awaitable[None]] | None = None,
        on_price_changes: Callable[[StationConfig, list[dict]], Awaitable[None]] | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self._on_alert = on_alert
        self._on_watch_events = on_watch_events
        self._on_price_changes = on_price_changes
        self._last_request_monotonic: float | None = None

    async def _emit_alert(self, text: str) -> None:
        if self._on_alert is None:
            return
        try:
            await self._on_alert(text)
        except Exception as exc:
            logger.warning("Failed sending alert notification: %s: %s", type(exc).__name__, exc)

    async def _emit_watch_events(self, station: StationConfig, events: list[dict]) -> None:
        if self._on_watch_events is None or not events:
            return
        try:
            await self._on_watch_events(station, events)
        except Exception as exc:
            logger.warning("Failed sending watch notifications: %s: %s", type(exc).__name__, exc)

    async def _emit_price_changes(self, station: StationConfig, events: list[dict]) -> None:
        if self._on_price_changes is None or not events:
            return
        try:
            await self._on_price_changes(station, events)
        except Exception as exc:
            logger.warning("Failed sending price-change notifications: %s: %s", type(exc).__name__, exc)

    def _now(self) -> datetime:
        return datetime.now(self.config.tz)

    def _now_iso(self) -> str:
        return self._now().replace(microsecond=0).isoformat()

    def _build_client(self) -> httpx.AsyncClient:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "uk-UA,uk;q=0.9",
        }
        timeout = httpx.Timeout(self.config.request_timeout_seconds)
        return httpx.AsyncClient(headers=headers, timeout=timeout, follow_redirects=True)

    async def _sleep(self, seconds: float, stop_event: asyncio.Event | None = None) -> bool:
        """Sleeps for `seconds`. Returns True if cancelled by stop_event."""
        if seconds <= 0:
            return False
        if stop_event is None:
            await asyncio.sleep(seconds)
            return False
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=seconds)
            return True
        except TimeoutError:
            return False

    async def _wait_polite_gap(
        self,
        stop_event: asyncio.Event | None = None,
        min_gap_override: float | None = None,
    ) -> bool:
        if self._last_request_monotonic is None:
            return False
        base_gap = (
            min_gap_override
            if min_gap_override is not None
            else float(self.config.min_request_delay_seconds)
        )
        target_gap = random.uniform(base_gap, base_gap * 1.45)
        elapsed = time.monotonic() - self._last_request_monotonic
        remaining = target_gap - elapsed
        if remaining > 0:
            logger.debug("Waiting %.1fs before next request (polite crawl delay)", remaining)
            return await self._sleep(remaining, stop_event)
        return False

    def _effective_interval(self, source: str, now: datetime) -> int:
        in_quiet = is_in_quiet_hours(
            now.hour, self.config.quiet_hours_start, self.config.quiet_hours_end
        )
        if source == "d0":
            if in_quiet and self.config.night_poll_interval_seconds > 0:
                return max(self.config.poll_interval_seconds, self.config.night_poll_interval_seconds)
            return self.config.poll_interval_seconds
        # d-1
        if in_quiet and self.config.night_poll_interval_seconds > 0:
            return max(
                self.config.prev_day_interval_seconds, self.config.night_poll_interval_seconds
            )
        return self.config.prev_day_interval_seconds

    async def collect_source(
        self,
        client: httpx.AsyncClient,
        station: StationConfig,
        source: str,
    ) -> SourceCollectResult:
        params = {"as": station.station_id}
        if source == "d-1":
            params["d"] = "-1"

        started_at = self._now_iso()
        self._last_request_monotonic = time.monotonic()
        http_status: int | None = None
        try:
            response = await client.get(BASE_URL, params=params)
            http_status = response.status_code
            response.raise_for_status()
            html = decode_bus_html(response.content)

            if "Табло автовокзала" not in html:
                raise ValueError("Unexpected HTML response (missing tablo header)")

            board = parse_tablo_html(html, station_id=station.station_id, source=source)
            finished_at = self._now_iso()
            upserted, snaps, price_events = self.db.save_board_with_events(
                board, captured_at=finished_at
            )
            watch_events = self.db.evaluate_watches_for_station(station.station_id)
            if watch_events:
                await self._emit_watch_events(station, watch_events)
            if price_events:
                logger.info(
                    "Detected %d price change(s) on [%s %s]",
                    len(price_events),
                    station.station_id,
                    station.station_name,
                )
                await self._emit_price_changes(station, price_events)
            self.db.record_collector_run(
                station_id=station.station_id,
                started_at=started_at,
                finished_at=finished_at,
                source=source,
                ok=True,
                board_timestamp=board.board_timestamp,
                rows_parsed=upserted,
            )
            logger.info(
                "Collected [%s %s] %s (%s): %d trips, %d new snapshots",
                station.station_id,
                station.station_name,
                source,
                board.board_timestamp or "unknown time",
                upserted,
                snaps,
            )
            return SourceCollectResult(
                station_id=station.station_id,
                source=source,
                ok=True,
                board_timestamp=board.board_timestamp,
                rows_parsed=upserted,
                snapshots_inserted=snaps,
                status_code=http_status,
            )
        except Exception as exc:
            finished_at = self._now_iso()
            if http_status == 403:
                err_msg = f"HTTP 403 Forbidden (retrying hourly): {exc}"
            else:
                err_msg = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "Failed collecting [%s %s] %s: %s",
                station.station_id,
                station.station_name,
                source,
                err_msg,
            )
            self.db.record_collector_run(
                station_id=station.station_id,
                started_at=started_at,
                finished_at=finished_at,
                source=source,
                ok=False,
                error_message=err_msg[:500],
            )
            return SourceCollectResult(
                station_id=station.station_id,
                source=source,
                ok=False,
                board_timestamp=None,
                rows_parsed=0,
                snapshots_inserted=0,
                status_code=http_status,
                error=err_msg,
            )

    async def collect_once(self, polite_gap_seconds: float = 5.0) -> list[SourceCollectResult]:
        """One-shot manual collection for CLI testing across all configured stations."""
        results: list[SourceCollectResult] = []
        async with self._build_client() as client:
            for station in self.config.stations:
                if await self._wait_polite_gap(min_gap_override=polite_gap_seconds):
                    break
                results.append(await self.collect_source(client, station, "d-1"))
                if await self._wait_polite_gap(min_gap_override=polite_gap_seconds):
                    break
                results.append(await self.collect_source(client, station, "d0"))
        return results

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        station_desc = ", ".join(f"{s.station_id}:{s.station_name}" for s in self.config.stations)
        quiet_desc = (
            f"{self.config.quiet_hours_start:02d}:00-{self.config.quiet_hours_end:02d}:00 "
            + (
                "paused"
                if self.config.night_poll_interval_seconds == 0
                else f"~{self.config.night_poll_interval_seconds}s"
            )
            if self.config.quiet_hours_start != self.config.quiet_hours_end
            else "disabled"
        )
        logger.info(
            "Starting polite collector for stations=[%s], d0~%ds (±%d%%), d-1~%ds, min_gap>=%ds, quiet=%s",
            station_desc,
            self.config.poll_interval_seconds,
            self.config.poll_jitter_percent,
            self.config.prev_day_interval_seconds,
            self.config.min_request_delay_seconds,
            quiet_desc,
        )

        now_m = time.monotonic()
        next_due: dict[tuple[str, str], float] = {}
        for idx, st in enumerate(self.config.stations):
            next_due[(st.station_id, "d-1")] = now_m + idx * 2
            next_due[(st.station_id, "d0")] = now_m + idx * 2 + 1

        consecutive_errors = 0
        alert_active = False
        last_board_ts: dict[str, str] = {}
        observed_period: dict[str, float] = {}
        stale_streaks: dict[str, int] = {}

        async with self._build_client() as client:
            while True:
                if stop_event is not None and stop_event.is_set():
                    logger.info("Collector stop requested; exiting loop.")
                    return

                # If configured for full night sleep (NIGHT_POLL_INTERVAL_SECONDS=0), sleep until quiet hours end
                now_local = self._now()
                if self.config.night_poll_interval_seconds == 0 and is_in_quiet_hours(
                    now_local.hour, self.config.quiet_hours_start, self.config.quiet_hours_end
                ):
                    sleep_sec = seconds_until_quiet_end(
                        now_local, self.config.quiet_hours_start, self.config.quiet_hours_end
                    )
                    logger.info(
                        "Quiet hours (%02d:00-%02d:00): sleeping %.0f min until %02d:00",
                        self.config.quiet_hours_start,
                        self.config.quiet_hours_end,
                        sleep_sec / 60.0,
                        self.config.quiet_hours_end,
                    )
                    if await self._sleep(sleep_sec, stop_event):
                        logger.info("Collector stop requested; exiting loop.")
                        return
                    # Reset due times on morning wake-up
                    wake_m = time.monotonic()
                    for idx, st in enumerate(self.config.stations):
                        next_due[(st.station_id, "d-1")] = wake_m + idx * 2
                        next_due[(st.station_id, "d0")] = wake_m + idx * 2 + 1
                    continue

                (station_id, source), due_at = min(next_due.items(), key=lambda kv: kv[1])
                wait_for_due = due_at - time.monotonic()
                if wait_for_due > 0:
                    if await self._sleep(wait_for_due, stop_event):
                        logger.info("Collector stop requested; exiting loop.")
                        return

                if await self._wait_polite_gap(stop_event):
                    logger.info("Collector stop requested; exiting loop.")
                    return

                station = self.config.get_station(station_id)
                res = await self.collect_source(client, station, source)

                if res.ok:
                    if alert_active:
                        alert_active = False
                        await self._emit_alert(
                            f"🟢 <b>Збирач відновив роботу</b>\n"
                            f"Станція: {station.station_name} ({station.station_id}), {source}, "
                            f"зібрано {res.rows_parsed} рейсів."
                        )
                    consecutive_errors = 0
                    now_after = self._now()
                    base_interval = self._effective_interval(source, now_after)
                    in_quiet = is_in_quiet_hours(
                        now_after.hour,
                        self.config.quiet_hours_start,
                        self.config.quiet_hours_end,
                    )

                    if source == "d0":
                        prev_ts = last_board_ts.get(station_id)
                        curr_ts = res.board_timestamp
                        if curr_ts and prev_ts and curr_ts == prev_ts:
                            stale_streaks[station_id] = stale_streaks.get(station_id, 0) + 1
                        else:
                            stale_streaks[station_id] = 0
                            if curr_ts and prev_ts:
                                prev_dt = parse_board_ts(prev_ts, self.config.tz)
                                curr_dt = parse_board_ts(curr_ts, self.config.tz)
                                if prev_dt and curr_dt:
                                    diff = (curr_dt - prev_dt).total_seconds()
                                    if 300 <= diff <= 1500:
                                        observed_period[station_id] = diff
                            if curr_ts:
                                last_board_ts[station_id] = curr_ts

                        delay, reason = compute_synced_d0_delay(
                            now=now_after,
                            board_timestamp=curr_ts,
                            prev_board_timestamp=prev_ts,
                            observed_period_seconds=observed_period.get(station_id),
                            stale_streak=stale_streaks.get(station_id, 0),
                            base_interval_seconds=base_interval,
                            jitter_percent=self.config.poll_jitter_percent,
                            in_quiet_hours=in_quiet,
                        )
                    else:
                        delay = jittered_seconds(base_interval, self.config.poll_jitter_percent)
                        reason = "normal"

                    next_due[(station_id, source)] = time.monotonic() + delay
                    logger.info(
                        "Next [%s] %s scheduled in %.0fs (~%.1f min) [%s]",
                        station.station_id,
                        source,
                        delay,
                        delay / 60.0,
                        reason,
                    )
                elif res.status_code == 403:
                    cooldown = jittered_seconds(3600, 15)
                    logger.warning(
                        "Received HTTP 403 Forbidden from bus.com.ua; waiting %.0fs (~%.0f min) before next check",
                        cooldown,
                        cooldown / 60.0,
                    )
                    if not alert_active:
                        alert_active = True
                        await self._emit_alert(
                            f"🔴 <b>HTTP 403 Forbidden від bus.com.ua</b>\n"
                            f"Станція: {station.station_name} ({station.station_id}, {source}).\n"
                            f"Переходжу на перевірку ~раз на годину. Деталі: /status"
                        )
                    resume_at = time.monotonic() + cooldown
                    for key in next_due:
                        if next_due[key] < resume_at:
                            next_due[key] = resume_at
                else:
                    consecutive_errors += 1
                    backoff = compute_backoff_seconds(consecutive_errors)
                    logger.warning(
                        "Transient error (status=%s); backing off %.0fs (~%.1f min) after %d consecutive error(s)",
                        res.status_code,
                        backoff,
                        backoff / 60.0,
                        consecutive_errors,
                    )
                    if consecutive_errors == 3 and not alert_active:
                        alert_active = True
                        await self._emit_alert(
                            f"🟡 <b>Збирач отримав {consecutive_errors} помилки підряд</b>\n"
                            f"Остання ({station.station_name}, {source}): {res.error or 'невідома помилка'}\n"
                            f"Наступна спроба через ~{backoff / 60.0:.0f} хв. Деталі: /status"
                        )
                    resume_at = time.monotonic() + backoff
                    for key in next_due:
                        if next_due[key] < resume_at:
                            next_due[key] = resume_at
