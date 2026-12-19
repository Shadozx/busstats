from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


@dataclass(frozen=True)
class StationConfig:
    station_id: str
    station_name: str


@dataclass(frozen=True)
class Config:
    bot_token: str
    stations: tuple[StationConfig, ...]
    poll_interval_seconds: int
    prev_day_interval_seconds: int
    min_request_delay_seconds: int
    poll_jitter_percent: int
    quiet_hours_start: int  # 0..23 inclusive, e.g. 0 = 00:00
    quiet_hours_end: int  # 0..23 exclusive, e.g. 5 = 05:00 (equal disables quiet hours)
    night_poll_interval_seconds: int  # 0 = pause completely during quiet hours; >0 = slow interval
    db_path: Path
    timezone_name: str
    allowed_user_ids: frozenset[int]
    admin_chat_id: int | None
    backup_hour: int  # 0..23, or -1 to disable scheduled Telegram DB backup
    forecast_lookback_days: int
    log_dir: Path
    log_retention_days: int
    request_timeout_seconds: float = 20.0

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    @property
    def station_id(self) -> str:
        return self.stations[0].station_id

    @property
    def station_name(self) -> str:
        return self.stations[0].station_name

    def get_station(self, station_id: str | None) -> StationConfig:
        if station_id:
            for st in self.stations:
                if st.station_id == station_id:
                    return st
        return self.stations[0]


def parse_stations(raw_stations: str, fallback_id: str, fallback_name: str) -> tuple[StationConfig, ...]:
    stations: list[StationConfig] = []
    seen: set[str] = set()

    if raw_stations.strip():
        for chunk in raw_stations.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if ":" in chunk:
                sid, sname = chunk.split(":", 1)
                sid = sid.strip()
                sname = sname.strip() or sid
            else:
                sid = chunk.strip()
                sname = sid
            if sid and sid not in seen:
                seen.add(sid)
                stations.append(StationConfig(station_id=sid, station_name=sname))

    if not stations:
        sid = fallback_id.strip() or "460280"
        sname = fallback_name.strip() or "ЛЬВІВ 2"
        stations.append(StationConfig(station_id=sid, station_name=sname))

    return tuple(stations)


def load_config(require_bot_token: bool = True) -> Config:
    load_dotenv()

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if require_bot_token and not bot_token:
        raise ValueError("BOT_TOKEN is required. Set it in .env or environment variables.")

    stations = parse_stations(
        raw_stations=os.getenv("STATIONS", ""),
        fallback_id=os.getenv("STATION_ID", "460280"),
        fallback_name=os.getenv("STATION_NAME", "ЛЬВІВ 2"),
    )

    poll_interval = max(120, int(os.getenv("POLL_INTERVAL_SECONDS", "600")))
    prev_day_interval = max(600, int(os.getenv("PREV_DAY_INTERVAL_SECONDS", "3600")))
    min_request_delay = max(10, int(os.getenv("MIN_REQUEST_DELAY_SECONDS", "45")))
    poll_jitter_percent = max(0, min(50, int(os.getenv("POLL_JITTER_PERCENT", "20"))))
    quiet_start = int(os.getenv("QUIET_HOURS_START", "0")) % 24
    quiet_end = int(os.getenv("QUIET_HOURS_END", "5")) % 24
    night_poll_raw = int(os.getenv("NIGHT_POLL_INTERVAL_SECONDS", "3600"))
    night_poll_interval = 0 if night_poll_raw <= 0 else max(600, night_poll_raw)

    db_path = Path(os.getenv("DB_PATH", "data/busstats.db").strip() or "data/busstats.db")
    log_dir = Path(os.getenv("LOG_DIR", "data/logs").strip() or "data/logs")
    log_retention_days = max(1, int(os.getenv("LOG_RETENTION_DAYS", "30")))
    timezone_name = os.getenv("TIMEZONE", "Europe/Kyiv").strip() or "Europe/Kyiv"
    lookback = max(7, int(os.getenv("FORECAST_LOOKBACK_DAYS", "90")))

    raw_allowed = os.getenv("ALLOWED_USER_IDS", "").strip()
    allowed: set[int] = set()
    first_allowed: int | None = None
    if raw_allowed:
        for chunk in raw_allowed.split(","):
            chunk = chunk.strip()
            if chunk:
                uid = int(chunk)
                allowed.add(uid)
                if first_allowed is None:
                    first_allowed = uid

    raw_admin = os.getenv("ADMIN_CHAT_ID", "").strip()
    admin_chat_id = int(raw_admin) if raw_admin else first_allowed

    raw_backup_hour = os.getenv("BACKUP_HOUR", "4").strip()
    backup_hour = int(raw_backup_hour) if raw_backup_hour else 4
    if backup_hour >= 0:
        backup_hour = backup_hour % 24
    else:
        backup_hour = -1

    return Config(
        bot_token=bot_token,
        stations=stations,
        poll_interval_seconds=poll_interval,
        prev_day_interval_seconds=prev_day_interval,
        min_request_delay_seconds=min_request_delay,
        poll_jitter_percent=poll_jitter_percent,
        quiet_hours_start=quiet_start,
        quiet_hours_end=quiet_end,
        night_poll_interval_seconds=night_poll_interval,
        db_path=db_path,
        timezone_name=timezone_name,
        allowed_user_ids=frozenset(allowed),
        admin_chat_id=admin_chat_id,
        backup_hour=backup_hour,
        forecast_lookback_days=lookback,
        log_dir=log_dir,
        log_retention_days=log_retention_days,
    )
