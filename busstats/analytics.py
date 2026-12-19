from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from busstats.config import StationConfig
from busstats.db import Database


def normalize_search_text(text: str) -> str:
    cleaned = text.strip().lower()
    cleaned = cleaned.replace("’", "'").replace("`", "'").replace("ʼ", "'")
    cleaned = cleaned.replace("—", "-").replace("–", "-")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


@dataclass(frozen=True)
class DestinationInfo:
    destination: str
    destination_ru: str | None
    active_on_board: int
    total_trips: int


@dataclass(frozen=True)
class DayForecastSlot:
    dep_time: str
    station_name: str
    route_ids: list[str]
    bus_models: list[str]
    avg_sold: float | None
    min_sold: int | None
    max_sold: int | None
    fill_rate_pct: float | None
    avg_remaining: float | None
    avg_initial: float | None
    avg_delay_min: float | None
    sales_samples: int
    departed_count: int
    cancelled_count: int
    cancel_rate_pct: float | None
    live_free_seats: int | None
    live_sold_seats: int | None
    live_status_code: str | None
    live_status_raw: str | None
    live_route_id: str | None
    live_dep_date: str | None


@dataclass(frozen=True)
class DayForecastReport:
    station_name: str
    is_multi_station: bool
    destination: str
    target_date: date
    weekday: int
    lookback_days: int
    board_timestamp: str | None
    slots: list[DayForecastSlot]
    suspended_times_count: int


@dataclass(frozen=True)
class LiveTripRow:
    station_id: str
    station_name: str
    dep_date: str
    dep_time: str
    arr_time: str | None
    route_id: str
    destination: str
    destination_note: str | None
    bus_model: str | None
    carrier: str | None
    price: float | None
    initial_free_seats: int | None
    last_free_seats: int | None
    sold_seats: int | None
    status_code: str
    status_raw: str
    platform: str | None
    arrived_platform_time: str | None
    sellout_risk: str | None = None  # 'high' | 'medium' | 'low' | None
    expected_more_sold: float | None = None
    risk_samples: int = 0


@dataclass(frozen=True)
class LiveBoardReport:
    station_name: str
    is_multi_station: bool
    destination: str
    board_timestamp: str | None
    trips: list[LiveTripRow]


@dataclass(frozen=True)
class HistoryTripRow:
    station_id: str
    station_name: str
    dep_date: str
    weekday: int
    dep_time: str
    route_id: str
    destination_note: str | None
    bus_model: str | None
    initial_free_seats: int | None
    last_free_seats: int | None
    sold_seats: int | None
    status_code: str
    status_raw: str
    actual_dep_time: str | None
    delay_minutes: int | None


@dataclass(frozen=True)
class HistoryReport:
    station_name: str
    is_multi_station: bool
    destination: str
    days: int
    rows: list[HistoryTripRow]
    suspended_hidden: int


@dataclass(frozen=True)
class WeeklyCell:
    avg_sold: float | None
    sales_samples: int
    total_runs: int


@dataclass(frozen=True)
class WeeklyMatrixReport:
    station_name: str
    destination: str
    lookback_days: int
    times: list[str]
    grid: dict[str, dict[int, WeeklyCell]]


@dataclass(frozen=True)
class BusModelSummary:
    bus_model: str
    carriers: list[str]
    total_runs: int
    departed_count: int
    cancelled_count: int
    cancel_rate_pct: float | None
    avg_capacity: float | None
    avg_sold: float | None
    avg_price: float | None


@dataclass(frozen=True)
class BusTimeSlot:
    dep_time: str
    station_name: str
    route_ids: list[str]
    bus_breakdown: list[tuple[str, int]]  # [(model_name, count), ...]
    carrier: str | None
    avg_capacity: float | None
    avg_price: float | None
    cancel_rate_pct: float | None


@dataclass(frozen=True)
class BusesReport:
    station_name: str
    is_multi_station: bool
    destination: str
    lookback_days: int
    models: list[BusModelSummary]
    schedule: list[BusTimeSlot]


@dataclass(frozen=True)
class TrendBucket:
    label: str
    avg_bought: float | None
    avg_share_pct: float | None
    samples: int


@dataclass(frozen=True)
class SalesTrendReport:
    station_name: str
    destination: str
    dep_time_filter: str | None
    lookback_days: int
    trips_analyzed: int
    avg_final_sold: float | None
    buckets: list[TrendBucket]


@dataclass(frozen=True)
class BestTripsReport:
    station_name: str
    is_multi_station: bool
    destination: str
    target_date: date
    weekday: int
    lookback_days: int
    emptiest: list[DayForecastSlot]
    most_reliable: list[DayForecastSlot]
    best_buses: list[DayForecastSlot]
    total_slots: int


@dataclass(frozen=True)
class TopDestinationRow:
    destination: str
    total_sold: int
    avg_sold: float | None
    trips_with_sales: int
    total_runs: int
    cancel_rate_pct: float | None


@dataclass(frozen=True)
class PeakHourRow:
    hour: int
    total_sold: int
    avg_sold: float | None
    trips_count: int


@dataclass(frozen=True)
class CarrierReliabilityRow:
    carrier: str
    departed_count: int
    cancelled_count: int
    cancel_rate_pct: float
    avg_delay_min: float | None


@dataclass(frozen=True)
class StationTopReport:
    station_name: str
    days: int
    top_destinations: list[TopDestinationRow]
    peak_hours: list[PeakHourRow]
    worst_carriers: list[CarrierReliabilityRow]
    best_carriers: list[CarrierReliabilityRow]


@dataclass(frozen=True)
class PriceSlotRow:
    dep_time: str
    station_name: str
    route_id: str
    price: float
    carrier: str | None
    bus_model: str | None


@dataclass(frozen=True)
class PriceChangeRow:
    station_name: str
    route_id: str
    destination: str
    carrier: str | None
    old_price: float
    new_price: float
    diff: float
    dep_date: str
    dep_time: str
    detected_at: str


@dataclass(frozen=True)
class PricesReport:
    station_name: str
    is_multi_station: bool
    destination: str
    min_price: float | None
    max_price: float | None
    slots: list[PriceSlotRow]
    changes: list[PriceChangeRow]


@dataclass(frozen=True)
class DigestDestinationItem:
    destination: str
    total_slots: int
    cancelled_times: list[str]
    comfort_times: list[str]
    busiest_times: list[tuple[str, float]]  # [(dep_time, avg_sold), ...]
    recent_price_changes: list[PriceChangeRow]


@dataclass(frozen=True)
class DigestReport:
    station_name: str
    target_date: date
    weekday: int
    items: list[DigestDestinationItem]


COMFORT_BUS_KEYWORDS: tuple[str, ...] = (
    "МЕРСЕДЕС",
    "MERCEDES",
    "ІВЕКО",
    "IVECO",
    "MAN",
    "МАН",
    "SETRA",
    "СЕТРА",
    "NEOPLAN",
    "НЕОПЛАН",
    "VOLVO",
    "ВОЛЬВО",
    "SCANIA",
    "ISUZU",
    "ІСУЗУ",
    "TEMSA",
    "SPRINTER",
    "СПРН",
    "СПНТ",
    "VITO",
    "RENAULT",
    "РЕНО",
    "FORD",
    "ФОРД",
    "VAN HOOL",
    "BOVA",
)


def is_comfort_bus(model: str | None) -> bool:
    if not model:
        return False
    upper = model.upper()
    return any(kw in upper for kw in COMFORT_BUS_KEYWORDS)


@dataclass(frozen=True)
class CollectorStatusReport:
    station_id: str
    station_name: str
    last_d0_at: str | None
    last_d0_board_ts: str | None
    last_d0_rows: int
    last_prev_at: str | None
    last_prev_board_ts: str | None
    last_prev_rows: int
    errors_24h: int
    total_runs_24h: int
    last_error_at: str | None
    last_error_msg: str | None
    total_trips: int
    total_snapshots: int
    on_board_now: int
    destinations_count: int
    min_dep_date: str | None
    max_dep_date: str | None
    days_with_data: int


TREND_BUCKETS: list[tuple[str, float, float]] = [
    # (label, min_lead_minutes_inclusive, max_lead_minutes_exclusive)
    ("> 6 год до виїзду", 360.0, 100000.0),
    ("3–6 год до виїзду", 180.0, 360.0),
    ("1–3 год до виїзду", 60.0, 180.0),
    ("30–60 хв до виїзду", 30.0, 60.0),
    ("< 30 хв до виїзду", -10.0, 30.0),
]


class AnalyticsService:
    def __init__(
        self,
        db: Database,
        station_id: str,
        station_name: str,
        tz: ZoneInfo,
        lookback_days: int = 90,
        include_legacy_runs: bool = True,
        stations: tuple[StationConfig, ...] | None = None,
    ) -> None:
        self.db = db
        self.station_id = station_id
        self.tz = tz
        self.lookback_days = lookback_days
        self.include_legacy_runs = include_legacy_runs

        if stations and len(stations) > 0:
            self.stations = stations
        else:
            self.stations = (StationConfig(station_id=station_id, station_name=station_name),)

        self._station_names: dict[str, str] = {s.station_id: s.station_name for s in self.stations}
        self.is_multi_station = len(self.stations) > 1
        if self.is_multi_station:
            if len(self.stations) <= 2:
                self.station_name = " + ".join(s.station_name for s in self.stations)
            else:
                self.station_name = f"Обрані станції ({len(self.stations)})"
        else:
            self.station_name = self.stations[0].station_name

    def _station_ids_clause(self, col: str = "station_id") -> tuple[str, tuple[str, ...]]:
        sids = tuple(s.station_id for s in self.stations)
        if len(sids) == 1:
            return f"{col} = ?", sids
        placeholders = ",".join("?" for _ in sids)
        return f"{col} IN ({placeholders})", sids

    def _station_label(self, station_id: str) -> str:
        return self._station_names.get(station_id, station_id)

    def _today(self) -> date:
        return datetime.now(self.tz).date()

    def _has_sufficient_sales_observation(self, row: dict, min_lead_minutes: int = 60) -> bool:
        """Exclude departed trips first seen right before/after departure from avg_sold."""
        if row["sold_seats"] is None:
            return False
        first_seen_raw = row.get("first_seen_at")
        if not first_seen_raw:
            return True
        try:
            first_seen = datetime.fromisoformat(first_seen_raw)
            sched_naive = datetime.strptime(f"{row['dep_date']} {row['dep_time']}", "%Y-%m-%d %H:%M")
            sched_dt = sched_naive.replace(tzinfo=self.tz)
            if first_seen.tzinfo is None:
                first_seen = first_seen.replace(tzinfo=self.tz)
            lead_min = (sched_dt - first_seen).total_seconds() / 60.0
            return lead_min >= min_lead_minutes
        except ValueError:
            return True

    def _runs_station_clause(self) -> tuple[str, tuple[str, ...]]:
        clause, params = self._station_ids_clause("station_id")
        if self.include_legacy_runs:
            return f"({clause} OR station_id IS NULL)", params
        return clause, params

    def _latest_board_timestamp(self, source: str = "d0") -> str | None:
        clause, params = self._runs_station_clause()
        with self.db.connection() as conn:
            row = conn.execute(
                f"""
                SELECT board_timestamp
                FROM collector_runs
                WHERE {clause} AND source = ? AND ok = 1
                ORDER BY id DESC
                LIMIT 1
                """,
                (*params, source),
            ).fetchone()
            return row["board_timestamp"] if row else None

    def list_destinations(self, query: str | None = None) -> list[DestinationInfo]:
        st_clause, st_params = self._station_ids_clause()
        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT destination,
                       MAX(destination_ru) AS destination_ru,
                       SUM(CASE WHEN on_board_now = 1 AND status_code != 'suspended' THEN 1 ELSE 0 END) AS active_on_board,
                       COUNT(*) AS total_trips
                FROM trips
                WHERE {st_clause}
                GROUP BY destination
                ORDER BY destination ASC
                """,
                st_params,
            ).fetchall()

        items = [
            DestinationInfo(
                destination=r["destination"],
                destination_ru=r["destination_ru"],
                active_on_board=int(r["active_on_board"]),
                total_trips=int(r["total_trips"]),
            )
            for r in rows
        ]

        if not query or not query.strip():
            return items

        q = normalize_search_text(query)
        exact: list[DestinationInfo] = []
        prefix: list[DestinationInfo] = []
        substring: list[DestinationInfo] = []

        for item in items:
            d_uk = normalize_search_text(item.destination)
            d_ru = normalize_search_text(item.destination_ru or "")

            if q == d_uk or (d_ru and q == d_ru):
                exact.append(item)
            elif d_uk.startswith(q) or (d_ru and d_ru.startswith(q)):
                prefix.append(item)
            elif q in d_uk or (d_ru and q in d_ru):
                substring.append(item)

        if exact:
            return exact

        prefix.sort(key=lambda x: (-x.active_on_board, -x.total_trips, x.destination))
        substring.sort(key=lambda x: (-x.active_on_board, -x.total_trips, x.destination))
        return prefix + substring

    def get_live_board(self, destination: str) -> LiveBoardReport:
        board_ts = self._latest_board_timestamp("d0")
        st_clause, st_params = self._station_ids_clause()
        cutoff_date = (self._today() - timedelta(days=self.lookback_days)).isoformat()

        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT station_id, dep_date, weekday, dep_time, arr_time, route_id, destination, destination_note,
                       bus_model, carrier, price,
                       COALESCE(max_free_seats, initial_free_seats) AS initial_free_seats,
                       last_free_seats, sold_seats,
                       status_code, status_raw, platform, arrived_platform_time
                FROM trips
                WHERE {st_clause} AND destination = ? AND on_board_now = 1
                ORDER BY dep_date ASC, dep_time ASC, station_id ASC, route_id ASC
                """,
                (*st_params, destination),
            ).fetchall()

            # Historical departed sales per (station_id, weekday, dep_time) for sellout risk
            hist_rows = conn.execute(
                f"""
                SELECT station_id, dep_date, weekday, dep_time, sold_seats, first_seen_at
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND dep_date >= ?
                  AND status_code = 'departed'
                  AND sold_seats IS NOT NULL
                """,
                (*st_params, destination, cutoff_date),
            ).fetchall()

        hist_sold: dict[tuple[str, int, str], list[int]] = {}
        for h in hist_rows:
            hd = dict(h)
            if self._has_sufficient_sales_observation(hd):
                hist_sold.setdefault(
                    (hd["station_id"], int(hd["weekday"]), hd["dep_time"]), []
                ).append(int(hd["sold_seats"]))

        trips: list[LiveTripRow] = []
        for r in rows:
            risk: str | None = None
            expected_more: float | None = None
            samples = 0

            if r["status_code"] in ("on_sale", "at_platform") and r["last_free_seats"] is not None:
                free_now = int(r["last_free_seats"])
                sold_now = int(r["sold_seats"] or 0)
                hist_vals = hist_sold.get((r["station_id"], int(r["weekday"]), r["dep_time"]), [])
                samples = len(hist_vals)

                if free_now <= 0:
                    risk = "high"
                    expected_more = 0.0
                elif samples > 0:
                    avg_total = sum(hist_vals) / samples
                    expected_more = max(0.0, avg_total - sold_now)
                    projected_free = free_now - expected_more
                    if free_now <= 2 or projected_free <= 2.0:
                        risk = "high"
                    elif free_now <= 6 or projected_free <= 6.0:
                        risk = "medium"
                    else:
                        risk = "low"
                elif free_now <= 3:
                    risk = "high"

            trips.append(
                LiveTripRow(
                    station_id=r["station_id"],
                    station_name=self._station_label(r["station_id"]),
                    dep_date=r["dep_date"],
                    dep_time=r["dep_time"],
                    arr_time=r["arr_time"],
                    route_id=r["route_id"],
                    destination=r["destination"],
                    destination_note=r["destination_note"],
                    bus_model=r["bus_model"],
                    carrier=r["carrier"],
                    price=r["price"],
                    initial_free_seats=r["initial_free_seats"],
                    last_free_seats=r["last_free_seats"],
                    sold_seats=r["sold_seats"],
                    status_code=r["status_code"],
                    status_raw=r["status_raw"],
                    platform=r["platform"],
                    arrived_platform_time=r["arrived_platform_time"],
                    sellout_risk=risk,
                    expected_more_sold=expected_more,
                    risk_samples=samples,
                )
            )
        return LiveBoardReport(
            station_name=self.station_name,
            is_multi_station=self.is_multi_station,
            destination=destination,
            board_timestamp=board_ts,
            trips=trips,
        )

    def get_day_forecast(
        self,
        destination: str,
        target_date: date | None = None,
        weekday: int | None = None,
    ) -> DayForecastReport:
        today = self._today()
        if target_date is not None:
            resolved_date = target_date
            resolved_weekday = target_date.weekday()
        elif weekday is not None:
            resolved_weekday = weekday % 7
            delta = (resolved_weekday - today.weekday()) % 7
            resolved_date = today + timedelta(days=delta)
        else:
            resolved_date = today
            resolved_weekday = today.weekday()

        cutoff_date = (today - timedelta(days=self.lookback_days)).isoformat()
        resolved_date_iso = resolved_date.isoformat()
        board_ts = self._latest_board_timestamp("d0")
        st_clause, st_params = self._station_ids_clause()

        with self.db.connection() as conn:
            hist_rows = conn.execute(
                f"""
                SELECT station_id, dep_date, dep_time, route_id, bus_model, status_code, first_seen_at,
                       COALESCE(max_free_seats, initial_free_seats) AS capacity_seats,
                       last_free_seats, sold_seats, delay_minutes
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND weekday = ?
                  AND dep_date >= ?
                ORDER BY dep_time ASC, station_id ASC
                """,
                (*st_params, destination, resolved_weekday, cutoff_date),
            ).fetchall()

            live_rows = conn.execute(
                f"""
                SELECT station_id, dep_date, dep_time, route_id, bus_model, status_code, status_raw,
                       last_free_seats, sold_seats
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND dep_date = ?
                  AND on_board_now = 1
                ORDER BY dep_time ASC, station_id ASC, route_id ASC
                """,
                (*st_params, destination, resolved_date_iso),
            ).fetchall()

        # Group by (dep_time, station_id) so multi-station keeps stations distinct
        by_key: dict[tuple[str, str], list[dict]] = {}
        for r in hist_rows:
            by_key.setdefault((r["dep_time"], r["station_id"]), []).append(dict(r))

        live_by_key: dict[tuple[str, str], dict] = {}
        for r in live_rows:
            key = (r["dep_time"], r["station_id"])
            existing = live_by_key.get(key)
            if existing is None or (
                existing["status_code"] == "suspended" and r["status_code"] != "suspended"
            ):
                live_by_key[key] = dict(r)

        all_keys = sorted(set(by_key.keys()) | set(live_by_key.keys()))

        slots: list[DayForecastSlot] = []
        suspended_only_count = 0

        for dep_time, sid in all_keys:
            records = by_key.get((dep_time, sid), [])
            live = live_by_key.get((dep_time, sid))

            non_suspended_hist = [x for x in records if x["status_code"] != "suspended"]
            live_is_suspended = live is not None and live["status_code"] == "suspended"

            if not non_suspended_hist and (live is None or live_is_suspended):
                suspended_only_count += 1
                continue

            route_ids = sorted(
                {x["route_id"] for x in non_suspended_hist}
                | ({live["route_id"]} if live else set())
            )

            model_counts = Counter(
                x["bus_model"] for x in non_suspended_hist if x.get("bus_model")
            )
            if not model_counts and live and live.get("bus_model"):
                model_counts[live["bus_model"]] += 1
            bus_models = [m for m, _ in model_counts.most_common(2)]

            departed = [x for x in non_suspended_hist if x["status_code"] == "departed"]
            cancelled = [x for x in non_suspended_hist if x["status_code"] == "cancelled"]

            departed_count = len(departed)
            cancelled_count = len(cancelled)
            finalized = departed_count + cancelled_count
            cancel_rate = (cancelled_count / finalized * 100.0) if finalized > 0 else None

            valid_sales_rows = [x for x in departed if self._has_sufficient_sales_observation(x)]
            sold_vals = [int(x["sold_seats"]) for x in valid_sales_rows]
            rem_vals = [x["last_free_seats"] for x in departed if x["last_free_seats"] is not None]
            cap_vals = [x["capacity_seats"] for x in departed if x["capacity_seats"] is not None]
            delay_vals = [x["delay_minutes"] for x in departed if x["delay_minutes"] is not None]

            avg_sold = (sum(sold_vals) / len(sold_vals)) if sold_vals else None
            min_sold = min(sold_vals) if sold_vals else None
            max_sold = max(sold_vals) if sold_vals else None
            avg_rem = (sum(rem_vals) / len(rem_vals)) if rem_vals else None
            avg_init = (sum(cap_vals) / len(cap_vals)) if cap_vals else None
            avg_delay = (sum(delay_vals) / len(delay_vals)) if delay_vals else None

            fill_rates = [
                min(100.0, max(0.0, x["sold_seats"] / x["capacity_seats"] * 100.0))
                for x in valid_sales_rows
                if x.get("capacity_seats") and x["capacity_seats"] > 0
            ]
            fill_rate_pct = (sum(fill_rates) / len(fill_rates)) if fill_rates else None

            slots.append(
                DayForecastSlot(
                    dep_time=dep_time,
                    station_name=self._station_label(sid),
                    route_ids=route_ids,
                    bus_models=bus_models,
                    avg_sold=avg_sold,
                    min_sold=min_sold,
                    max_sold=max_sold,
                    fill_rate_pct=fill_rate_pct,
                    avg_remaining=avg_rem,
                    avg_initial=avg_init,
                    avg_delay_min=avg_delay,
                    sales_samples=len(sold_vals),
                    departed_count=departed_count,
                    cancelled_count=cancelled_count,
                    cancel_rate_pct=cancel_rate,
                    live_free_seats=live["last_free_seats"] if live else None,
                    live_sold_seats=live["sold_seats"] if live else None,
                    live_status_code=live["status_code"] if live else None,
                    live_status_raw=live["status_raw"] if live else None,
                    live_route_id=live["route_id"] if live else None,
                    live_dep_date=live["dep_date"] if live else None,
                )
            )

        return DayForecastReport(
            station_name=self.station_name,
            is_multi_station=self.is_multi_station,
            destination=destination,
            target_date=resolved_date,
            weekday=resolved_weekday,
            lookback_days=self.lookback_days,
            board_timestamp=board_ts,
            slots=slots,
            suspended_times_count=suspended_only_count,
        )

    def get_history(self, destination: str, days: int = 14) -> HistoryReport:
        today = self._today()
        start_date = (today - timedelta(days=max(1, days) - 1)).isoformat()
        end_date = today.isoformat()
        st_clause, st_params = self._station_ids_clause()

        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT station_id, dep_date, weekday, dep_time, route_id, destination_note, bus_model,
                       COALESCE(max_free_seats, initial_free_seats) AS initial_free_seats,
                       last_free_seats, sold_seats,
                       status_code, status_raw, actual_dep_time, delay_minutes
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND dep_date >= ?
                  AND dep_date <= ?
                ORDER BY dep_date DESC, dep_time DESC, station_id ASC, route_id ASC
                """,
                (*st_params, destination, start_date, end_date),
            ).fetchall()

        result_rows: list[HistoryTripRow] = []
        suspended_hidden = 0

        for r in rows:
            if r["status_code"] == "suspended":
                suspended_hidden += 1
                continue
            result_rows.append(
                HistoryTripRow(
                    station_id=r["station_id"],
                    station_name=self._station_label(r["station_id"]),
                    dep_date=r["dep_date"],
                    weekday=int(r["weekday"]),
                    dep_time=r["dep_time"],
                    route_id=r["route_id"],
                    destination_note=r["destination_note"],
                    bus_model=r["bus_model"],
                    initial_free_seats=r["initial_free_seats"],
                    last_free_seats=r["last_free_seats"],
                    sold_seats=r["sold_seats"],
                    status_code=r["status_code"],
                    status_raw=r["status_raw"],
                    actual_dep_time=r["actual_dep_time"],
                    delay_minutes=r["delay_minutes"],
                )
            )

        return HistoryReport(
            station_name=self.station_name,
            is_multi_station=self.is_multi_station,
            destination=destination,
            days=days,
            rows=result_rows,
            suspended_hidden=suspended_hidden,
        )

    def get_weekly_matrix(self, destination: str) -> WeeklyMatrixReport:
        today = self._today()
        cutoff_date = (today - timedelta(days=self.lookback_days)).isoformat()
        st_clause, st_params = self._station_ids_clause()

        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT dep_date, dep_time, weekday, status_code, sold_seats, first_seen_at
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND dep_date >= ?
                  AND status_code != 'suspended'
                ORDER BY dep_time ASC
                """,
                (*st_params, destination, cutoff_date),
            ).fetchall()

        raw_grid: dict[str, dict[int, list[dict]]] = {}
        for r in rows:
            raw_grid.setdefault(r["dep_time"], {}).setdefault(int(r["weekday"]), []).append(dict(r))

        times = sorted(raw_grid.keys())
        grid: dict[str, dict[int, WeeklyCell]] = {}

        for t in times:
            grid[t] = {}
            for wd in range(7):
                entries = raw_grid[t].get(wd, [])
                departed = [e for e in entries if e["status_code"] == "departed"]
                sold_vals = [
                    e["sold_seats"] for e in departed if self._has_sufficient_sales_observation(e)
                ]
                avg_sold = (sum(sold_vals) / len(sold_vals)) if sold_vals else None
                grid[t][wd] = WeeklyCell(
                    avg_sold=avg_sold,
                    sales_samples=len(sold_vals),
                    total_runs=len(entries),
                )

        return WeeklyMatrixReport(
            station_name=self.station_name,
            destination=destination,
            lookback_days=self.lookback_days,
            times=times,
            grid=grid,
        )

    def get_buses_report(self, destination: str) -> BusesReport:
        today = self._today()
        cutoff_date = (today - timedelta(days=self.lookback_days)).isoformat()
        st_clause, st_params = self._station_ids_clause()

        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT station_id, dep_date, dep_time, route_id, bus_model, carrier, price,
                       status_code, first_seen_at,
                       COALESCE(max_free_seats, initial_free_seats) AS capacity_seats,
                       sold_seats
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND dep_date >= ?
                  AND status_code != 'suspended'
                ORDER BY dep_time ASC, station_id ASC
                """,
                (*st_params, destination, cutoff_date),
            ).fetchall()

        by_model: dict[str, list[dict]] = {}
        by_time_station: dict[tuple[str, str], list[dict]] = {}

        for r in rows:
            item = dict(r)
            model_key = (item.get("bus_model") or "Невідомо").strip()
            by_model.setdefault(model_key, []).append(item)
            by_time_station.setdefault((item["dep_time"], item["station_id"]), []).append(item)

        models: list[BusModelSummary] = []
        for model_name, items in by_model.items():
            carriers = sorted({x["carrier"] for x in items if x.get("carrier")})
            departed = [x for x in items if x["status_code"] == "departed"]
            cancelled = [x for x in items if x["status_code"] == "cancelled"]
            finalized = len(departed) + len(cancelled)
            cancel_rate = (len(cancelled) / finalized * 100.0) if finalized > 0 else None

            caps = [x["capacity_seats"] for x in items if x.get("capacity_seats") is not None]
            prices = [x["price"] for x in items if x.get("price") is not None]
            sold_vals = [
                x["sold_seats"] for x in departed if self._has_sufficient_sales_observation(x)
            ]

            models.append(
                BusModelSummary(
                    bus_model=model_name,
                    carriers=carriers,
                    total_runs=len(items),
                    departed_count=len(departed),
                    cancelled_count=len(cancelled),
                    cancel_rate_pct=cancel_rate,
                    avg_capacity=(sum(caps) / len(caps)) if caps else None,
                    avg_sold=(sum(sold_vals) / len(sold_vals)) if sold_vals else None,
                    avg_price=(sum(prices) / len(prices)) if prices else None,
                )
            )
        models.sort(key=lambda m: (-m.total_runs, m.bus_model))

        schedule: list[BusTimeSlot] = []
        for (dep_time, sid), items in sorted(by_time_station.items()):
            model_counter = Counter((x.get("bus_model") or "Невідомо").strip() for x in items)
            carrier_counter = Counter(x["carrier"] for x in items if x.get("carrier"))
            top_carrier = carrier_counter.most_common(1)[0][0] if carrier_counter else None
            route_ids = sorted({x["route_id"] for x in items})
            caps = [x["capacity_seats"] for x in items if x.get("capacity_seats") is not None]
            prices = [x["price"] for x in items if x.get("price") is not None]
            departed_cnt = sum(1 for x in items if x["status_code"] == "departed")
            cancelled_cnt = sum(1 for x in items if x["status_code"] == "cancelled")
            finalized = departed_cnt + cancelled_cnt

            schedule.append(
                BusTimeSlot(
                    dep_time=dep_time,
                    station_name=self._station_label(sid),
                    route_ids=route_ids,
                    bus_breakdown=model_counter.most_common(3),
                    carrier=top_carrier,
                    avg_capacity=(sum(caps) / len(caps)) if caps else None,
                    avg_price=(sum(prices) / len(prices)) if prices else None,
                    cancel_rate_pct=(cancelled_cnt / finalized * 100.0) if finalized > 0 else None,
                )
            )

        return BusesReport(
            station_name=self.station_name,
            is_multi_station=self.is_multi_station,
            destination=destination,
            lookback_days=self.lookback_days,
            models=models,
            schedule=schedule,
        )

    def get_sales_trend(self, destination: str, dep_time: str | None = None) -> SalesTrendReport:
        today = self._today()
        cutoff_date = (today - timedelta(days=self.lookback_days)).isoformat()
        st_clause, st_params = self._station_ids_clause()

        time_clause = "AND dep_time = ?" if dep_time else ""
        params: list = [*st_params, destination, cutoff_date]
        if dep_time:
            params.append(dep_time)

        with self.db.connection() as conn:
            trip_rows = conn.execute(
                f"""
                SELECT id, dep_date, dep_time, first_seen_at, status_code,
                       COALESCE(max_free_seats, initial_free_seats) AS capacity_seats,
                       sold_seats
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND dep_date >= ?
                  AND status_code = 'departed'
                  AND sold_seats IS NOT NULL
                  {time_clause}
                """,
                params,
            ).fetchall()

            valid_trips = [
                dict(r)
                for r in trip_rows
                if self._has_sufficient_sales_observation(dict(r))
                and r["capacity_seats"] is not None
            ]

            if not valid_trips:
                return SalesTrendReport(
                    station_name=self.station_name,
                    destination=destination,
                    dep_time_filter=dep_time,
                    lookback_days=self.lookback_days,
                    trips_analyzed=0,
                    avg_final_sold=None,
                    buckets=[TrendBucket(label=lbl, avg_bought=None, avg_share_pct=None, samples=0) for lbl, _, _ in TREND_BUCKETS],
                )

            trip_ids = [t["id"] for t in valid_trips]
            placeholders = ",".join("?" for _ in trip_ids)
            snaps = conn.execute(
                f"""
                SELECT trip_id, captured_at, free_seats
                FROM trip_snapshots
                WHERE trip_id IN ({placeholders})
                  AND free_seats IS NOT NULL
                ORDER BY captured_at ASC
                """,
                trip_ids,
            ).fetchall()

        snaps_by_trip: dict[int, list[dict]] = {}
        for s in snaps:
            snaps_by_trip.setdefault(int(s["trip_id"]), []).append(dict(s))

        # Per bucket accumulate bought counts and share % of final sales
        bucket_bought: dict[str, list[int]] = {lbl: [] for lbl, _, _ in TREND_BUCKETS}
        bucket_share: dict[str, list[float]] = {lbl: [] for lbl, _, _ in TREND_BUCKETS}
        analyzed_finals: list[int] = []

        for trip in valid_trips:
            trip_snaps = snaps_by_trip.get(int(trip["id"]), [])
            if not trip_snaps:
                continue

            sched_dt = datetime.strptime(
                f"{trip['dep_date']} {trip['dep_time']}", "%Y-%m-%d %H:%M"
            ).replace(tzinfo=self.tz)
            capacity = int(trip["capacity_seats"])
            final_sold = int(trip["sold_seats"])
            analyzed_finals.append(final_sold)

            # Build (lead_minutes, bought_so_far) timeline ordered from earliest to latest
            timeline: list[tuple[float, int]] = []
            for s in trip_snaps:
                try:
                    cap_dt = datetime.fromisoformat(s["captured_at"])
                    if cap_dt.tzinfo is None:
                        cap_dt = cap_dt.replace(tzinfo=self.tz)
                except ValueError:
                    continue
                lead_min = (sched_dt - cap_dt).total_seconds() / 60.0
                bought = max(0, capacity - int(s["free_seats"]))
                timeline.append((lead_min, bought))

            if not timeline:
                continue

            # For each bucket, find the latest known state at or before the end of that bucket
            # (min_lead_minutes is the end of the bucket closer to departure)
            first_lead = timeline[0][0]
            for label, min_lead, max_lead in TREND_BUCKETS:
                # Only evaluate bucket if trip was already observed before bucket ended
                if first_lead < min_lead:
                    continue
                # Snapshot with smallest lead >= min_lead (latest state by the end of this window)
                eligible = [b for lead, b in timeline if lead >= min_lead]
                if not eligible:
                    continue
                bought_at_window = eligible[-1]
                bucket_bought[label].append(bought_at_window)
                if final_sold > 0:
                    bucket_share[label].append(min(100.0, bought_at_window / final_sold * 100.0))

        buckets: list[TrendBucket] = []
        for label, _, _ in TREND_BUCKETS:
            b_vals = bucket_bought[label]
            s_vals = bucket_share[label]
            buckets.append(
                TrendBucket(
                    label=label,
                    avg_bought=(sum(b_vals) / len(b_vals)) if b_vals else None,
                    avg_share_pct=(sum(s_vals) / len(s_vals)) if s_vals else None,
                    samples=len(b_vals),
                )
            )

        return SalesTrendReport(
            station_name=self.station_name,
            destination=destination,
            dep_time_filter=dep_time,
            lookback_days=self.lookback_days,
            trips_analyzed=len(analyzed_finals),
            avg_final_sold=(sum(analyzed_finals) / len(analyzed_finals)) if analyzed_finals else None,
            buckets=buckets,
        )

    def export_csv(self, destination: str, days: int = 30) -> tuple[bytes, int]:
        """Exports trip history for destination as UTF-8-BOM CSV bytes for Excel."""
        today = self._today()
        start_date = (today - timedelta(days=max(1, days) - 1)).isoformat()
        end_date = today.isoformat()
        st_clause, st_params = self._station_ids_clause()
        weekdays_uk = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]

        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT station_id, dep_date, weekday, dep_time, arr_time, route_id,
                       origin, destination, destination_note, bus_model, carrier, price,
                       platform, arrived_platform_time,
                       COALESCE(max_free_seats, initial_free_seats) AS initial_free_seats,
                       last_free_seats, sold_seats,
                       status_code, status_raw, actual_dep_time, delay_minutes
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND dep_date >= ?
                  AND dep_date <= ?
                ORDER BY dep_date DESC, dep_time ASC, station_id ASC
                """,
                (*st_params, destination, start_date, end_date),
            ).fetchall()

        from busstats.formatting import localize_status_uk

        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")
        writer.writerow(
            [
                "Станція_ID",
                "Станція",
                "Дата",
                "День",
                "Відпр",
                "Приб",
                "Рейс",
                "Звідки",
                "Куди",
                "Примітка",
                "Автобус",
                "Перевізник",
                "Ціна_грн",
                "Було_вільних",
                "Стало_вільних",
                "Купили_місць",
                "Орієнт_виручка_грн",
                "Статус_код",
                "Статус",
                "Факт_відпр",
                "Запізнення_хв",
            ]
        )

        for r in rows:
            price = r["price"]
            sold = r["sold_seats"]
            est_rev = f"{price * sold:.2f}" if (price is not None and sold is not None) else ""
            wd_idx = int(r["weekday"])
            status_uk = localize_status_uk(
                r["status_code"],
                r["status_raw"],
                platform=r["platform"],
                arrived_platform_time=r["arrived_platform_time"],
                actual_dep_time=r["actual_dep_time"],
                delay_minutes=r["delay_minutes"],
            )
            writer.writerow(
                [
                    r["station_id"],
                    self._station_label(r["station_id"]),
                    r["dep_date"],
                    weekdays_uk[wd_idx] if 0 <= wd_idx < 7 else wd_idx,
                    r["dep_time"],
                    r["arr_time"] or "",
                    r["route_id"],
                    r["origin"],
                    r["destination"],
                    r["destination_note"] or "",
                    r["bus_model"] or "",
                    r["carrier"] or "",
                    f"{price:.2f}" if price is not None else "",
                    r["initial_free_seats"] if r["initial_free_seats"] is not None else "",
                    r["last_free_seats"] if r["last_free_seats"] is not None else "",
                    sold if sold is not None else "",
                    est_rev,
                    r["status_code"],
                    status_uk,
                    r["actual_dep_time"] or "",
                    r["delay_minutes"] if r["delay_minutes"] is not None else "",
                ]
            )

        return buf.getvalue().encode("utf-8-sig"), len(rows)

    def get_best_trips(
        self,
        destination: str,
        target_date: date | None = None,
        weekday: int | None = None,
    ) -> BestTripsReport:
        forecast = self.get_day_forecast(destination, target_date=target_date, weekday=weekday)
        viable = [
            s
            for s in forecast.slots
            if not (s.cancel_rate_pct is not None and s.cancel_rate_pct >= 99.9 and s.live_status_code != "on_sale")
            and s.live_status_code != "cancelled"
        ]

        # 1) Emptiest: prefer historical avg_remaining (or live_free_seats fallback)
        emptiest_candidates = [
            s for s in viable if (s.avg_remaining is not None or s.live_free_seats is not None)
        ]
        emptiest = sorted(
            emptiest_candidates,
            key=lambda s: (
                0 if s.avg_sold is not None else 1,
                s.avg_sold if s.avg_sold is not None else 999.0,
                -(s.avg_remaining if s.avg_remaining is not None else float(s.live_free_seats or 0)),
                s.dep_time,
            ),
        )[:4]

        # 2) Most reliable: lowest cancel rate, highest departed sample, lowest delay
        reliable_candidates = [s for s in viable if s.departed_count > 0]
        most_reliable = sorted(
            reliable_candidates,
            key=lambda s: (
                s.cancel_rate_pct if s.cancel_rate_pct is not None else 100.0,
                max(0.0, s.avg_delay_min or 0.0),
                -s.departed_count,
                s.dep_time,
            ),
        )[:4]

        # 3) Best buses: prioritize comfort models (Mercedes, Iveco, MAN, Isuzu, etc.)
        comfort_slots = [s for s in viable if any(is_comfort_bus(m) for m in s.bus_models)]
        if comfort_slots:
            best_buses = sorted(
                comfort_slots,
                key=lambda s: (
                    s.cancel_rate_pct if s.cancel_rate_pct is not None else 50.0,
                    s.dep_time,
                ),
            )[:6]
        else:
            best_buses = []

        return BestTripsReport(
            station_name=forecast.station_name,
            is_multi_station=forecast.is_multi_station,
            destination=forecast.destination,
            target_date=forecast.target_date,
            weekday=forecast.weekday,
            lookback_days=forecast.lookback_days,
            emptiest=emptiest,
            most_reliable=most_reliable,
            best_buses=best_buses,
            total_slots=len(forecast.slots),
        )

    def get_station_top(self, days: int = 30) -> StationTopReport:
        today = self._today()
        start_date = (today - timedelta(days=max(1, days) - 1)).isoformat()
        end_date = today.isoformat()
        st_clause, st_params = self._station_ids_clause()

        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT destination, dep_date, dep_time, carrier, status_code,
                       sold_seats, delay_minutes, first_seen_at
                FROM trips
                WHERE {st_clause}
                  AND dep_date >= ?
                  AND dep_date <= ?
                  AND status_code != 'suspended'
                """,
                (*st_params, start_date, end_date),
            ).fetchall()

        by_dest: dict[str, list[dict]] = {}
        by_hour: dict[int, list[dict]] = {}
        by_carrier: dict[str, list[dict]] = {}

        for r in rows:
            item = dict(r)
            by_dest.setdefault(item["destination"], []).append(item)
            try:
                hour = int(item["dep_time"].split(":")[0])
                by_hour.setdefault(hour, []).append(item)
            except (ValueError, IndexError):
                pass
            if item.get("carrier"):
                by_carrier.setdefault(item["carrier"], []).append(item)

        top_dests: list[TopDestinationRow] = []
        for dest, items in by_dest.items():
            # Use sold_seats from trips where sold_seats > 0 or valid departed observation
            sales_vals = [
                int(x["sold_seats"])
                for x in items
                if x["sold_seats"] is not None
                and (
                    (x["status_code"] == "departed" and self._has_sufficient_sales_observation(x))
                    or int(x["sold_seats"]) > 0
                )
            ]
            dep_cnt = sum(1 for x in items if x["status_code"] == "departed")
            canc_cnt = sum(1 for x in items if x["status_code"] == "cancelled")
            fin = dep_cnt + canc_cnt
            top_dests.append(
                TopDestinationRow(
                    destination=dest,
                    total_sold=sum(sales_vals),
                    avg_sold=(sum(sales_vals) / len(sales_vals)) if sales_vals else None,
                    trips_with_sales=len(sales_vals),
                    total_runs=len(items),
                    cancel_rate_pct=(canc_cnt / fin * 100.0) if fin > 0 else None,
                )
            )
        top_dests.sort(key=lambda d: (-d.total_sold, -d.total_runs, d.destination))

        peak_hours: list[PeakHourRow] = []
        for hour, items in by_hour.items():
            sales_vals = [
                int(x["sold_seats"])
                for x in items
                if x["sold_seats"] is not None
                and (
                    (x["status_code"] == "departed" and self._has_sufficient_sales_observation(x))
                    or int(x["sold_seats"]) > 0
                )
            ]
            if not sales_vals:
                continue
            peak_hours.append(
                PeakHourRow(
                    hour=hour,
                    total_sold=sum(sales_vals),
                    avg_sold=sum(sales_vals) / len(sales_vals),
                    trips_count=len(sales_vals),
                )
            )
        peak_hours.sort(key=lambda h: (-h.total_sold, h.hour))

        carriers_list: list[CarrierReliabilityRow] = []
        for carrier, items in by_carrier.items():
            dep_items = [x for x in items if x["status_code"] == "departed"]
            canc_cnt = sum(1 for x in items if x["status_code"] == "cancelled")
            fin = len(dep_items) + canc_cnt
            if fin < 3:
                continue
            delays = [x["delay_minutes"] for x in dep_items if x["delay_minutes"] is not None]
            carriers_list.append(
                CarrierReliabilityRow(
                    carrier=carrier,
                    departed_count=len(dep_items),
                    cancelled_count=canc_cnt,
                    cancel_rate_pct=canc_cnt / fin * 100.0,
                    avg_delay_min=(sum(delays) / len(delays)) if delays else None,
                )
            )

        worst_carriers = sorted(
            [c for c in carriers_list if c.cancelled_count > 0],
            key=lambda c: (-c.cancel_rate_pct, -c.cancelled_count, c.carrier),
        )[:5]
        best_carriers = sorted(
            [c for c in carriers_list if c.departed_count >= 3],
            key=lambda c: (c.cancel_rate_pct, max(0.0, c.avg_delay_min or 0.0), -c.departed_count),
        )[:5]

        return StationTopReport(
            station_name=self.station_name,
            days=days,
            top_destinations=top_dests[:10],
            peak_hours=peak_hours[:6],
            worst_carriers=worst_carriers,
            best_carriers=best_carriers,
        )

    def find_upcoming_trips_for_watch(
        self, destination: str, dep_time: str | None = None
    ) -> list[LiveTripRow]:
        board = self.get_live_board(destination)
        candidates = [
            t for t in board.trips if t.status_code in ("on_sale", "at_platform")
        ]
        if dep_time:
            candidates = [t for t in candidates if t.dep_time == dep_time]
        return candidates

    def get_recent_price_changes(
        self, days: int = 30, destination: str | None = None
    ) -> list[PriceChangeRow]:
        since_iso = (datetime.now(self.tz) - timedelta(days=max(1, days))).replace(microsecond=0).isoformat()
        st_clause, st_params = self._station_ids_clause()
        dest_clause = "AND destination = ?" if destination else ""
        params: list = [*st_params, since_iso]
        if destination:
            params.append(destination)

        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT station_id, route_id, destination, carrier,
                       old_price, new_price, diff, dep_date, dep_time, detected_at
                FROM price_changes
                WHERE {st_clause} AND detected_at >= ? {dest_clause}
                ORDER BY detected_at DESC, id DESC
                LIMIT 40
                """,
                params,
            ).fetchall()

        return [
            PriceChangeRow(
                station_name=self._station_label(r["station_id"]),
                route_id=r["route_id"],
                destination=r["destination"],
                carrier=r["carrier"],
                old_price=float(r["old_price"]),
                new_price=float(r["new_price"]),
                diff=float(r["diff"]),
                dep_date=r["dep_date"],
                dep_time=r["dep_time"],
                detected_at=r["detected_at"],
            )
            for r in rows
        ]

    def get_prices_report(self, destination: str, days: int = 30) -> PricesReport:
        st_clause, st_params = self._station_ids_clause()
        cutoff_date = (self._today() - timedelta(days=max(7, days))).isoformat()

        with self.db.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT station_id, dep_time, route_id, price, carrier, bus_model, last_seen_at
                FROM trips
                WHERE {st_clause}
                  AND destination = ?
                  AND dep_date >= ?
                  AND price IS NOT NULL
                  AND status_code != 'suspended'
                ORDER BY dep_time ASC, last_seen_at DESC, id DESC
                """,
                (*st_params, destination, cutoff_date),
            ).fetchall()

        # Keep latest known price per (station_id, dep_time, route_id)
        latest_by_key: dict[tuple[str, str, str], dict] = {}
        for r in rows:
            key = (r["station_id"], r["dep_time"], r["route_id"])
            if key not in latest_by_key:
                latest_by_key[key] = dict(r)

        slots = [
            PriceSlotRow(
                dep_time=item["dep_time"],
                station_name=self._station_label(item["station_id"]),
                route_id=item["route_id"],
                price=float(item["price"]),
                carrier=item["carrier"],
                bus_model=item["bus_model"],
            )
            for _, item in sorted(latest_by_key.items(), key=lambda kv: (kv[0][1], kv[0][0], kv[0][2]))
        ]

        prices = [s.price for s in slots]
        changes = self.get_recent_price_changes(days=90, destination=destination)

        return PricesReport(
            station_name=self.station_name,
            is_multi_station=self.is_multi_station,
            destination=destination,
            min_price=min(prices) if prices else None,
            max_price=max(prices) if prices else None,
            slots=slots,
            changes=changes,
        )

    def build_digest(self, favorites: list[str], target_date: date) -> DigestReport:
        items: list[DigestDestinationItem] = []
        for dest in favorites:
            forecast = self.get_day_forecast(dest, target_date=target_date)
            cancelled_times = [
                f"{s.dep_time}" + (f" [{s.station_name}]" if forecast.is_multi_station else "")
                for s in forecast.slots
                if s.live_status_code == "cancelled"
            ]
            comfort_times = [
                f"{s.dep_time} ({'/'.join(m for m in s.bus_models if is_comfort_bus(m))})"
                for s in forecast.slots
                if any(is_comfort_bus(m) for m in s.bus_models)
                and s.live_status_code != "cancelled"
            ]
            busiest = sorted(
                [(s.dep_time, s.avg_sold) for s in forecast.slots if s.avg_sold is not None],
                key=lambda x: -x[1],
            )[:3]
            recent_prices = self.get_recent_price_changes(days=2, destination=dest)
            items.append(
                DigestDestinationItem(
                    destination=dest,
                    total_slots=len(forecast.slots),
                    cancelled_times=cancelled_times,
                    comfort_times=comfort_times[:6],
                    busiest_times=busiest,
                    recent_price_changes=recent_prices[:3],
                )
            )
        return DigestReport(
            station_name=self.station_name,
            target_date=target_date,
            weekday=target_date.weekday(),
            items=items,
        )

    def get_collector_status(self) -> CollectorStatusReport:
        now = datetime.now(self.tz)
        since_24h = (now - timedelta(hours=24)).replace(microsecond=0).isoformat()
        clause, st_params = self._runs_station_clause()
        trip_clause, trip_params = self._station_ids_clause()

        with self.db.connection() as conn:
            d0 = conn.execute(
                f"""
                SELECT finished_at, board_timestamp, rows_parsed
                FROM collector_runs
                WHERE {clause} AND source = 'd0' AND ok = 1
                ORDER BY id DESC
                LIMIT 1
                """,
                st_params,
            ).fetchone()

            prev = conn.execute(
                f"""
                SELECT finished_at, board_timestamp, rows_parsed
                FROM collector_runs
                WHERE {clause} AND source = 'd-1' AND ok = 1
                ORDER BY id DESC
                LIMIT 1
                """,
                st_params,
            ).fetchone()

            runs_24h = conn.execute(
                f"""
                SELECT COUNT(*) AS total_runs,
                       SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS error_runs
                FROM collector_runs
                WHERE {clause} AND started_at >= ?
                """,
                (*st_params, since_24h),
            ).fetchone()

            last_err = conn.execute(
                f"""
                SELECT finished_at, error_message
                FROM collector_runs
                WHERE {clause} AND ok = 0
                ORDER BY id DESC
                LIMIT 1
                """,
                st_params,
            ).fetchone()

            trip_stats = conn.execute(
                f"""
                SELECT COUNT(*) AS total_trips,
                       SUM(CASE WHEN on_board_now = 1 THEN 1 ELSE 0 END) AS on_board_now,
                       COUNT(DISTINCT destination) AS destinations_count,
                       MIN(dep_date) AS min_date,
                       MAX(dep_date) AS max_date,
                       COUNT(DISTINCT dep_date) AS days_count
                FROM trips
                WHERE {trip_clause}
                """,
                trip_params,
            ).fetchone()

            snap_row = conn.execute(
                f"""
                SELECT COUNT(*) AS cnt
                FROM trip_snapshots s
                JOIN trips t ON t.id = s.trip_id
                WHERE {self._station_ids_clause('t.station_id')[0]}
                """,
                trip_params,
            ).fetchone()

        return CollectorStatusReport(
            station_id=self.station_id,
            station_name=self.station_name,
            last_d0_at=d0["finished_at"] if d0 else None,
            last_d0_board_ts=d0["board_timestamp"] if d0 else None,
            last_d0_rows=int(d0["rows_parsed"]) if d0 else 0,
            last_prev_at=prev["finished_at"] if prev else None,
            last_prev_board_ts=prev["board_timestamp"] if prev else None,
            last_prev_rows=int(prev["rows_parsed"]) if prev else 0,
            errors_24h=int(runs_24h["error_runs"] or 0) if runs_24h else 0,
            total_runs_24h=int(runs_24h["total_runs"] or 0) if runs_24h else 0,
            last_error_at=last_err["finished_at"] if last_err else None,
            last_error_msg=last_err["error_message"] if last_err else None,
            total_trips=int(trip_stats["total_trips"] or 0),
            total_snapshots=int(snap_row["cnt"] or 0),
            on_board_now=int(trip_stats["on_board_now"] or 0),
            destinations_count=int(trip_stats["destinations_count"] or 0),
            min_dep_date=trip_stats["min_date"],
            max_dep_date=trip_stats["max_date"],
            days_with_data=int(trip_stats["days_count"] or 0),
        )
