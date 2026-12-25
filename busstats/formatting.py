from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from busstats.analytics import (
    BestTripsReport,
    BusesReport,
    CollectorStatusReport,
    DayForecastReport,
    DestinationInfo,
    DigestReport,
    HistoryReport,
    LiveBoardReport,
    PriceChangeRow,
    PricesReport,
    SalesTrendReport,
    StationTopReport,
    WeeklyMatrixReport,
)

WEEKDAY_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]
WEEKDAY_FULL = [
    "понеділок",
    "вівторок",
    "середа",
    "четвер",
    "п'ятниця",
    "субота",
    "неділя",
]

WEEKDAY_ALIASES: dict[str, int] = {
    "пн": 0,
    "пон": 0,
    "понеділок": 0,
    "mon": 0,
    "вт": 1,
    "вів": 1,
    "вівторок": 1,
    "tue": 1,
    "ср": 2,
    "сер": 2,
    "середа": 2,
    "wed": 2,
    "чт": 3,
    "чет": 3,
    "четвер": 3,
    "thu": 3,
    "пт": 4,
    "п'ят": 4,
    "пят": 4,
    "п'ятниця": 4,
    "пятниця": 4,
    "fri": 4,
    "сб": 5,
    "суб": 5,
    "субота": 5,
    "sat": 5,
    "нд": 6,
    "нед": 6,
    "неділя": 6,
    "sun": 6,
}

DATE_TOKEN_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})(?:\.(\d{2}|\d{4}))?$")
TIME_TOKEN_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


@dataclass(frozen=True)
class ParsedDaySpec:
    target_date: date | None
    weekday: int | None


def parse_day_token(token: str, today: date) -> ParsedDaySpec | None:
    t = token.strip().lower().replace("’", "'").replace("`", "'").replace("ʼ", "'")
    if not t:
        return None

    if t in ("сьогодні", "сг", "today"):
        return ParsedDaySpec(target_date=today, weekday=today.weekday())
    if t in ("завтра", "зв", "tomorrow"):
        d = today + timedelta(days=1)
        return ParsedDaySpec(target_date=d, weekday=d.weekday())
    if t in ("післязавтра",):
        d = today + timedelta(days=2)
        return ParsedDaySpec(target_date=d, weekday=d.weekday())

    if t in WEEKDAY_ALIASES:
        wd = WEEKDAY_ALIASES[t]
        return ParsedDaySpec(target_date=None, weekday=wd)

    m = DATE_TOKEN_RE.match(t)
    if m:
        day = int(m.group(1))
        month = int(m.group(2))
        year_str = m.group(3)
        if year_str is None:
            year = today.year
            try:
                candidate = date(year, month, day)
            except ValueError:
                return None
            # If user asks e.g. 05.01 in late December, assume next year
            if (today - candidate).days > 60:
                try:
                    candidate = date(year + 1, month, day)
                except ValueError:
                    return None
        else:
            year = int(year_str)
            if year < 100:
                year += 2000
            try:
                candidate = date(year, month, day)
            except ValueError:
                return None
        return ParsedDaySpec(target_date=candidate, weekday=candidate.weekday())

    return None


def split_destination_and_day(text: str, today: date) -> tuple[str, ParsedDaySpec | None]:
    """Splits e.g. 'Старий Добротвір пт' -> ('Старий Добротвір', ParsedDaySpec(weekday=4))."""
    cleaned = text.strip()
    if not cleaned:
        return "", None

    parts = cleaned.split()
    if len(parts) >= 2:
        spec = parse_day_token(parts[-1], today)
        if spec is not None:
            return " ".join(parts[:-1]).strip(), spec

    return cleaned, None


def split_destination_and_days_count(text: str, default_days: int = 14) -> tuple[str, int]:
    cleaned = text.strip()
    if not cleaned:
        return "", default_days

    parts = cleaned.split()
    if len(parts) >= 2 and parts[-1].isdigit():
        days = max(1, min(365, int(parts[-1])))
        return " ".join(parts[:-1]).strip(), days

    return cleaned, default_days


def split_destination_and_time(text: str) -> tuple[str, str | None]:
    """Splits e.g. 'Луцьк 17:00' -> ('Луцьк', '17:00')."""
    cleaned = text.strip()
    if not cleaned:
        return "", None
    parts = cleaned.split()
    if len(parts) >= 2:
        m = TIME_TOKEN_RE.match(parts[-1])
        if m:
            hh, mm = int(m.group(1)), int(m.group(2))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                return " ".join(parts[:-1]).strip(), f"{hh:02d}:{mm:02d}"
    return cleaned, None


def _fmt_date_short(iso_date: str) -> str:
    d = date.fromisoformat(iso_date)
    return d.strftime("%d.%m")


def _fmt_iso_dt_short(iso_dt: str | None) -> str:
    if not iso_dt:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_dt)
        return dt.strftime("%d.%m %H:%M")
    except ValueError:
        return iso_dt


def _fmt_num(val: float | None, decimals: int = 1) -> str:
    if val is None:
        return "—"
    if decimals == 0:
        return f"{round(val):.0f}"
    return f"{val:.{decimals}f}"


def localize_status_uk(
    status_code: str,
    status_raw: str,
    *,
    platform: str | None = None,
    arrived_platform_time: str | None = None,
    actual_dep_time: str | None = None,
    delay_minutes: int | None = None,
) -> str:
    """Translates raw bus.com.ua Russian status strings into clean Ukrainian."""
    raw = (status_raw or "").strip()
    lower = raw.lower()

    if status_code == "departed":
        if actual_dep_time:
            if delay_minutes is not None and delay_minutes >= 5:
                return f"виїхав {actual_dep_time} (+{delay_minutes} хв)"
            return f"виїхав {actual_dep_time}"
        return "виїхав"
    if status_code == "cancelled":
        return "скасовано"
    if status_code == "suspended":
        return "тимч. не курсує"
    if status_code == "on_sale":
        return "у продажу"
    if status_code == "at_platform":
        plat = platform
        arr = arrived_platform_time
        if plat is None and arr is None:
            m = re.search(
                r"на\s+платформ[еі]\s*([^\s(]*)\s*(?:\(приб[ыу]л[ао]?\s+(\d{2}:\d{2})\s*\))?",
                raw,
                re.I,
            )
            if m:
                cand_p = (m.group(1) or "").strip()
                if cand_p and not cand_p.startswith("("):
                    plat = cand_p
                if m.group(2):
                    arr = m.group(2)
        base = f"на платформі {plat}" if plat else "на платформі"
        if arr:
            base += f" (прибув {arr})"
        return base

    if "билеты распроданы" in lower or "распродан" in lower:
        return "квитки розпродано"
    if "задерж" in lower or "опоздан" in lower:
        return "затримується"
    if "по прибыти" in lower:
        return "по прибутті"
    if "продажа закрыта" in lower or "закрыт" in lower:
        return "продаж закрито"
    if "посадка" in lower:
        return "посадка"
    return raw or "невідомо"


def _status_badge(
    status_code: str,
    status_raw: str,
    *,
    platform: str | None = None,
    arrived_platform_time: str | None = None,
    actual_dep_time: str | None = None,
    delay_minutes: int | None = None,
) -> str:
    uk_text = localize_status_uk(
        status_code,
        status_raw,
        platform=platform,
        arrived_platform_time=arrived_platform_time,
        actual_dep_time=actual_dep_time,
        delay_minutes=delay_minutes,
    )
    if status_code == "departed":
        return f"✅ {html.escape(uk_text)}"
    if status_code == "cancelled":
        return f"❌ {html.escape(uk_text)}"
    if status_code == "suspended":
        return f"⏸ {html.escape(uk_text)}"
    if status_code in ("at_platform", "on_sale"):
        return f"🟢 {html.escape(uk_text)}"
    if uk_text == "квитки розпродано":
        return f"🔴 {html.escape(uk_text)}"
    if uk_text == "затримується":
        return f"⏳ {html.escape(uk_text)}"
    if uk_text == "по прибутті":
        return f"🟡 {html.escape(uk_text)}"
    return html.escape(uk_text)


def format_day_forecast(report: DayForecastReport) -> str:
    wd_name = WEEKDAY_FULL[report.weekday]
    date_str = report.target_date.strftime("%d.%m.%Y")
    header = [
        f"🔮 <b>Прогноз: {html.escape(report.station_name)} → {html.escape(report.destination)}</b>",
        f"📅 {wd_name.capitalize()}, {date_str} (історія за {report.lookback_days} дн.)",
    ]
    if report.board_timestamp:
        header.append(f"🕒 Табло оновлено: {html.escape(report.board_timestamp)}")

    if not report.slots:
        lines = header + [
            "",
            "Немає активних рейсів на цей день тижня у базі.",
        ]
        if report.suspended_times_count:
            lines.append(
                f"<i>(Сховано {report.suspended_times_count} рейсів зі статусом «Тимчасово не курсує»)</i>"
            )
        return "\n".join(lines)

    lines = header + [""]
    for slot in report.slots:
        st_prefix = f"[{html.escape(slot.station_name)}] " if report.is_multi_station else ""
        meta_bits: list[str] = []
        if slot.route_ids:
            meta_bits.append(f"№{', '.join(slot.route_ids[:2])}")
        if slot.bus_models:
            meta_bits.append("/".join(slot.bus_models[:2]))
        meta_str = f" ({html.escape(' · '.join(meta_bits))})" if meta_bits else ""

        # Line 1: icon + time + station/meta + live status right up front
        live_suffix = ""
        if slot.live_status_code == "cancelled":
            icon = "❌"
            live_suffix = " — <b>скасовано</b>"
        elif slot.live_status_code == "departed":
            icon = "✅"
            rem = f" (лишалось {slot.live_free_seats} віл.)" if slot.live_free_seats is not None else ""
            live_suffix = f" — <b>виїхав</b>{rem}"
        elif slot.live_status_code is not None and slot.live_free_seats is not None:
            sold_now = f" (купили {slot.live_sold_seats})" if slot.live_sold_seats is not None else ""
            if slot.live_free_seats == 0:
                icon = "🔴"
                live_suffix = f" — <b>місць немає</b>{sold_now}"
            else:
                icon = "🟢"
                live_suffix = f" — <b>зараз: {slot.live_free_seats} віл.</b>{sold_now}"
        elif slot.live_status_code is not None:
            icon = "🟡"
            uk_st = localize_status_uk(slot.live_status_code, slot.live_status_raw or "")
            live_suffix = f" — <b>{html.escape(uk_st)}</b>"
        else:
            icon = "⚪"

        top_line = f"{icon} <b>{slot.dep_time}</b> {st_prefix}{meta_str.lstrip()}{live_suffix}"
        # Clean extra space if neither station prefix nor meta exists
        top_line = top_line.replace("  ", " ").replace(" —", " —")

        # Line 2: clearly labeled historical stats ("зазвичай:")
        hist_parts: list[str] = []
        if slot.avg_sold is not None:
            details: list[str] = []
            if slot.sales_samples >= 2 and slot.min_sold is not None and slot.max_sold is not None:
                details.append(f"{slot.min_sold}–{slot.max_sold}")
            if slot.fill_rate_pct is not None:
                details.append(f"{slot.fill_rate_pct:.0f}%")
            detail_str = f" ({', '.join(details)})" if details else ""
            rem_part = (
                f", лишалось ~{_fmt_num(slot.avg_remaining)}"
                if slot.avg_remaining is not None
                else ""
            )
            hist_parts.append(
                f"купили ~<b>{_fmt_num(slot.avg_sold)}</b>{detail_str}{rem_part} (n={slot.sales_samples})"
            )
        else:
            hist_parts.append("ще немає історії")

        if slot.cancel_rate_pct is not None:
            if slot.cancelled_count > 0:
                hist_parts.append(
                    f"скас. {slot.cancel_rate_pct:.0f}% ({slot.cancelled_count}/{slot.departed_count + slot.cancelled_count})"
                )
            else:
                hist_parts.append(f"скас. 0% (0/{slot.departed_count})")

        if slot.avg_delay_min is not None and slot.avg_delay_min >= 4:
            hist_parts.append(f"запізн. ~+{slot.avg_delay_min:.0f} хв")

        hist_line = f"   📊 <i>зазвичай:</i> {' · '.join(hist_parts)}"
        lines.append(f"{top_line}\n{hist_line}")
        lines.append("")

    if lines and lines[-1] == "":
        lines.pop()

    if report.suspended_times_count:
        lines.append("")
        lines.append(
            f"<i>Сховано рейсів «Тимчасово не курсує»: {report.suspended_times_count}</i>"
        )

    return "\n".join(lines)


def format_live_board(report: LiveBoardReport) -> str:
    header = [
        f"🚌 <b>Зараз на табло: {html.escape(report.station_name)} → {html.escape(report.destination)}</b>"
    ]
    if report.board_timestamp:
        header.append(f"🕒 Станом на: {html.escape(report.board_timestamp)}")

    if not report.trips:
        return "\n".join(header + ["", "На поточному табло рейсів до цього пункту немає."])

    active = [t for t in report.trips if t.status_code != "suspended"]
    suspended = [t for t in report.trips if t.status_code == "suspended"]

    lines = header + [""]
    current_date: str | None = None

    for trip in active:
        if trip.dep_date != current_date:
            current_date = trip.dep_date
            d_obj = date.fromisoformat(trip.dep_date)
            lines.append(f"📅 <b>{d_obj.strftime('%d.%m.%Y')} ({WEEKDAY_SHORT[d_obj.weekday()]})</b>")

        st_prefix = f"[{html.escape(trip.station_name)}] " if report.is_multi_station else ""
        note = f" [{html.escape(trip.destination_note)}]" if trip.destination_note else ""
        arr = f"→{trip.arr_time}" if trip.arr_time else ""
        bus = f" · {html.escape(trip.bus_model)}" if trip.bus_model else ""

        if trip.last_free_seats is not None:
            sold_txt = (
                f"купили <b>{trip.sold_seats}</b> (було {trip.initial_free_seats})"
                if trip.sold_seats is not None and trip.initial_free_seats is not None
                else ""
            )
            seats_part = f"вільних: <b>{trip.last_free_seats}</b>"
            if sold_txt:
                seats_part += f", {sold_txt}"
        else:
            seats_part = "місця: —"

        status_str = _status_badge(
            trip.status_code,
            trip.status_raw,
            platform=trip.platform,
            arrived_platform_time=trip.arrived_platform_time,
        )
        risk_line = ""
        if trip.sellout_risk == "high":
            if trip.expected_more_sold is not None and trip.expected_more_sold >= 1:
                risk_line = f"\n   🔴 ризик розпродажу (зазвичай беруть ще ~+{trip.expected_more_sold:.0f})"
            else:
                risk_line = "\n   🔴 дуже мало місць — краще брати зараз"
        elif trip.sellout_risk == "medium":
            more_s = f" (зазвичай ще ~+{trip.expected_more_sold:.0f})" if (trip.expected_more_sold and trip.expected_more_sold >= 1) else ""
            risk_line = f"\n   🟡 середній ризик розпродажу{more_s}"
        elif trip.sellout_risk == "low" and trip.risk_samples > 0:
            more_s = f" (очікується ще ~+{trip.expected_more_sold:.0f})" if (trip.expected_more_sold and trip.expected_more_sold >= 1) else ""
            risk_line = f"\n   🟢 місць має вистачити{more_s}"

        price_bit = f" · {trip.price:.0f} грн" if trip.price is not None else ""
        lines.append(
            f"• {st_prefix}<b>{trip.dep_time}</b>{arr} №{html.escape(trip.route_id)}{note}{bus}{price_bit}\n"
            f"   {seats_part} · {status_str}{risk_line}"
        )

    if not active and suspended:
        lines.append("Усі рейси на табло зараз мають статус «Тимчасово не курсує»:")
        for trip in suspended[:15]:
            lines.append(f"• {trip.dep_time} ({_fmt_date_short(trip.dep_date)}) №{html.escape(trip.route_id)} — ⏸ тимч. не курсує")
    elif suspended:
        lines.append("")
        lines.append(f"<i>Ще {len(suspended)} рейсів на табло зі статусом «Тимчасово не курсує».</i>")

    return "\n".join(lines)


def format_history(report: HistoryReport) -> str:
    header = [
        f"📜 <b>Історія за {report.days} дн.: {html.escape(report.station_name)} → {html.escape(report.destination)}</b>"
    ]
    if not report.rows:
        lines = header + ["", "За цей період записів ще немає."]
        if report.suspended_hidden:
            lines.append(f"<i>(Сховано {report.suspended_hidden} «Тимчасово не курсує»)</i>")
        return "\n".join(lines)

    lines = header + [""]
    current_date: str | None = None

    for row in report.rows:
        if row.dep_date != current_date:
            current_date = row.dep_date
            lines.append(f"📅 <b>{_fmt_date_short(row.dep_date)} ({WEEKDAY_SHORT[row.weekday]})</b>")

        if row.initial_free_seats is not None and row.last_free_seats is not None:
            seats_str = f"віл. {row.initial_free_seats}→{row.last_free_seats} (купили <b>{row.sold_seats}</b>)"
        else:
            seats_str = "місця: н/д"

        st_prefix = f"[{html.escape(row.station_name)}] " if report.is_multi_station else ""
        bus_bit = f" ({html.escape(row.bus_model)})" if row.bus_model else ""
        st = _status_badge(
            row.status_code,
            row.status_raw,
            actual_dep_time=row.actual_dep_time,
            delay_minutes=row.delay_minutes,
        )
        lines.append(f"• {st_prefix}<b>{row.dep_time}</b> №{html.escape(row.route_id)}{bus_bit} | {seats_str} | {st}")

    if report.suspended_hidden:
        lines.append("")
        lines.append(f"<i>Сховано рейсів «Тимчасово не курсує»: {report.suspended_hidden}</i>")

    return "\n".join(lines)


def format_weekly_matrix(report: WeeklyMatrixReport) -> str:
    header = [
        f"📊 <b>Тиждень: {html.escape(report.station_name)} → {html.escape(report.destination)}</b>",
        f"Середня к-сть проданих місць (за {report.lookback_days} дн.):",
    ]
    if not report.times:
        return "\n".join(header + ["", "Недостатньо даних для побудови таблиці."])

    table_lines = ["Час    Пн  Вт  Ср  Чт  Пт  Сб  Нд"]
    has_any_sales = False

    for t in report.times:
        cells = []
        for wd in range(7):
            cell = report.grid[t][wd]
            if cell.avg_sold is not None:
                has_any_sales = True
                val = f"{round(cell.avg_sold):3d}"
            elif cell.total_runs > 0:
                val = "  ·"
            else:
                val = "  -"
            cells.append(val)
        table_lines.append(f"{t} " + " ".join(cells))

    body = "<pre>" + html.escape("\n".join(table_lines)) + "</pre>"
    footer = ["<i>«-» — рейсу немає, «·» — рейс був, але ще збираються дані про продажі.</i>"]
    if not has_any_sales:
        footer.append(
            "<i>Щойно перші рейси пройдуть повний цикл від появи на табло до відправлення, тут з'являться середні продажі.</i>"
        )

    return "\n".join(header + ["", body, ""] + footer)


def format_buses_report(report: BusesReport) -> str:
    header = [
        f"🚍 <b>Автобуси на маршруті: {html.escape(report.station_name)} → {html.escape(report.destination)}</b>",
        f"За останні {report.lookback_days} дн.:",
    ]
    if not report.models and not report.schedule:
        return "\n".join(header + ["", "Немає даних про автобуси на цьому маршруті."])

    lines = header + ["", "<b>Які моделі їздять:</b>"]
    for m in report.models:
        bits = [f"{m.total_runs} рейс."]
        if m.avg_capacity is not None:
            bits.append(f"~{round(m.avg_capacity)} місць")
        if m.avg_price is not None:
            bits.append(f"~{m.avg_price:.0f} грн")
        if m.avg_sold is not None:
            bits.append(f"купили ~{m.avg_sold:.1f}")
        if m.cancel_rate_pct is not None and m.cancelled_count > 0:
            bits.append(f"скасув. {m.cancel_rate_pct:.0f}%")
        carriers_txt = f"\n   <i>{html.escape(', '.join(m.carriers[:2]))}</i>" if m.carriers else ""
        lines.append(f"• <b>{html.escape(m.bus_model)}</b> — {' · '.join(bits)}{carriers_txt}")

    lines.extend(["", "<b>По годинах відправлення:</b>"])
    for slot in report.schedule:
        st_prefix = f"[{html.escape(slot.station_name)}] " if report.is_multi_station else ""
        total_m = sum(cnt for _, cnt in slot.bus_breakdown)
        if len(slot.bus_breakdown) == 1:
            bus_desc = slot.bus_breakdown[0][0]
        else:
            bus_desc = " / ".join(
                f"{name} ({round(cnt / total_m * 100)}%)" for name, cnt in slot.bus_breakdown
            )
        extra_bits: list[str] = []
        if slot.avg_capacity is not None:
            extra_bits.append(f"~{round(slot.avg_capacity)} м.")
        if slot.avg_price is not None:
            extra_bits.append(f"{slot.avg_price:.0f} грн")
        if slot.cancel_rate_pct is not None and slot.cancel_rate_pct > 0:
            extra_bits.append(f"скас. {slot.cancel_rate_pct:.0f}%")
        extra_str = f" · {', '.join(extra_bits)}" if extra_bits else ""
        carrier_str = f" · <i>{html.escape(slot.carrier)}</i>" if slot.carrier else ""
        lines.append(
            f"• {st_prefix}<b>{slot.dep_time}</b> — <b>{html.escape(bus_desc)}</b>{extra_str}{carrier_str}"
        )

    return "\n".join(lines)


def format_sales_trend(report: SalesTrendReport) -> str:
    time_suffix = f" (рейс {report.dep_time_filter})" if report.dep_time_filter else ""
    header = [
        f"📈 <b>Динаміка викупу: {html.escape(report.station_name)} → {html.escape(report.destination)}{html.escape(time_suffix)}</b>",
    ]
    if report.trips_analyzed == 0:
        return "\n".join(
            header
            + [
                "",
                "Ще недостатньо завершених рейсів, відстежених заздалегідь (>60 хв до виїзду).",
                "Щойно кілька рейсів пройдуть повний цикл збору, тут з'явиться графік, коли саме розкуповують квитки.",
            ]
        )

    header.append(
        f"Проаналізовано рейсів: <b>{report.trips_analyzed}</b> · "
        f"у середньому купують: <b>{_fmt_num(report.avg_final_sold)}</b> місць"
    )
    lines = header + ["", "Скільки квитків уже куплено на кожному етапі:"]

    bar_lines: list[str] = []
    for b in report.buckets:
        if b.avg_bought is None:
            bar_lines.append(f"{b.label:<18}  н/д")
            continue
        pct = b.avg_share_pct if b.avg_share_pct is not None else 0.0
        filled = max(0, min(10, round(pct / 10.0)))
        bar = "█" * filled + "░" * (10 - filled)
        pct_str = f"{pct:3.0f}%" if b.avg_share_pct is not None else "  —"
        bar_lines.append(f"{b.label:<18} {bar} ~{b.avg_bought:4.1f} ({pct_str}, n={b.samples})")

    lines.append("<pre>" + html.escape("\n".join(bar_lines)) + "</pre>")
    lines.append(
        "<i>Порада: можна вказати конкретний час, напр. <code>/trend Луцьк 17:00</code>.</i>"
    )
    return "\n".join(lines)


def format_best_trips(report: BestTripsReport) -> str:
    wd_name = WEEKDAY_FULL[report.weekday]
    date_str = report.target_date.strftime("%d.%m.%Y")
    header = [
        f"🏆 <b>Найкращі рейси: {html.escape(report.station_name)} → {html.escape(report.destination)}</b>",
        f"📅 {wd_name.capitalize()}, {date_str} (з {report.total_slots} активних рейсів)",
    ]
    if report.total_slots == 0:
        return "\n".join(header + ["", "На цей день немає активних рейсів у базі."])

    def _slot_line(slot) -> str:
        st_p = f"[{html.escape(slot.station_name)}] " if report.is_multi_station else ""
        bus = f" · {html.escape('/'.join(slot.bus_models[:2]))}" if slot.bus_models else ""
        bits: list[str] = []
        if slot.avg_sold is not None:
            rem = f", віл. ~{slot.avg_remaining:.0f}" if slot.avg_remaining is not None else ""
            bits.append(f"купили ~{slot.avg_sold:.1f}{rem}")
        elif slot.live_free_seats is not None:
            bits.append(f"зараз {slot.live_free_seats} віл.")
        if slot.cancel_rate_pct is not None:
            bits.append(f"скас. {slot.cancel_rate_pct:.0f}%")
        if slot.avg_delay_min is not None and slot.avg_delay_min >= 4:
            bits.append(f"+{slot.avg_delay_min:.0f} хв")
        info = " · ".join(bits) if bits else "на табло"
        return f"• {st_p}<b>{slot.dep_time}</b>{bus} — {info}"

    lines = header
    if report.emptiest:
        lines.extend(["", "🟢 <b>Найвільніші (найменше людей):</b>"])
        lines.extend(_slot_line(s) for s in report.emptiest)

    if report.most_reliable:
        lines.extend(["", "✅ <b>Найнадійніші (мінімум скасувань і запізнень):</b>"])
        lines.extend(_slot_line(s) for s in report.most_reliable)

    if report.best_buses:
        lines.extend(["", "🚍 <b>Комфортніші автобуси (Мерседес / Івеко / MAN / Isuzu...):</b>"])
        lines.extend(_slot_line(s) for s in report.best_buses)
    else:
        lines.extend(
            [
                "",
                "🚍 <b>Автобуси:</b> на цей день їздять стандартні моделі (детальніше: <code>/buses</code>).",
            ]
        )

    return "\n".join(lines)


def format_station_top(report: StationTopReport) -> str:
    header = [
        f"🔥 <b>Аналітика станції: {html.escape(report.station_name)}</b>",
        f"За останні {report.days} дн.:",
    ]
    lines = header

    if report.top_destinations:
        lines.extend(["", "<b>Топ найзавантаженіших напрямків:</b>"])
        for idx, d in enumerate(report.top_destinations, 1):
            if d.total_sold > 0:
                avg_s = f", ~{d.avg_sold:.1f}/рейс" if d.avg_sold is not None else ""
                canc = f", скас. {d.cancel_rate_pct:.0f}%" if (d.cancel_rate_pct and d.cancel_rate_pct > 0) else ""
                lines.append(
                    f"{idx}. <b>{html.escape(d.destination)}</b> — купили <b>{d.total_sold}</b> місць{avg_s}{canc}"
                )
            else:
                lines.append(f"{idx}. <b>{html.escape(d.destination)}</b> — {d.total_runs} рейсів")
    else:
        lines.extend(["", "Поки недостатньо даних по напрямках."])

    if report.peak_hours:
        lines.extend(["", "⏰ <b>Пікові години за купленими квитками:</b>"])
        for h in report.peak_hours:
            avg_s = f" (~{h.avg_sold:.1f}/рейс)" if h.avg_sold is not None else ""
            lines.append(
                f"• <b>{h.hour:02d}:00–{h.hour:02d}:59</b> — <b>{h.total_sold}</b> квитків{avg_s}"
            )

    if report.worst_carriers:
        lines.extend(["", "⚠️ <b>Найчастіші скасування (перевізники):</b>"])
        for c in report.worst_carriers:
            tot = c.departed_count + c.cancelled_count
            lines.append(
                f"• <b>{html.escape(c.carrier)}</b> — {c.cancel_rate_pct:.0f}% скасувань ({c.cancelled_count}/{tot})"
            )

    if report.best_carriers:
        lines.extend(["", "✅ <b>Найнадійніші перевізники:</b>"])
        for c in report.best_carriers:
            tot = c.departed_count + c.cancelled_count
            delay_s = f", запізн. ~+{c.avg_delay_min:.0f} хв" if (c.avg_delay_min and c.avg_delay_min >= 3) else ""
            lines.append(
                f"• <b>{html.escape(c.carrier)}</b> — скасувань {c.cancel_rate_pct:.0f}% ({c.cancelled_count}/{tot}){delay_s}"
            )

    return "\n".join(lines)


def format_watch_event(station_name: str, ev: dict) -> str:
    ev_type = ev["event_type"]
    dest = html.escape(ev["destination"])
    dep_time = ev["dep_time"]
    dep_date = _fmt_date_short(ev["dep_date"])
    route_id = html.escape(ev["route_id"])
    bus = f" ({html.escape(ev['bus_model'])})" if ev.get("bus_model") else ""
    title = f"<b>{html.escape(station_name)} → {dest}</b> · {dep_date} о <b>{dep_time}</b> (№{route_id}{bus})"

    if ev_type == "cancelled":
        return f"❌ <b>РЕЙС СКАСОВАНО!</b>\n{title}\nСтеження завершено."
    if ev_type == "departed":
        act = ev.get("actual_dep_time") or ""
        delay = ev.get("delay_minutes")
        delay_s = f" (+{delay} хв)" if (delay is not None and delay >= 5) else ""
        return f"✅ <b>Автобус виїхав</b> {act}{delay_s}\n{title}\nСтеження завершено."
    if ev_type == "platform":
        st_uk = localize_status_uk(
            "at_platform",
            ev.get("status_raw") or "",
            platform=ev.get("platform"),
            arrived_platform_time=ev.get("arrived_platform_time"),
        )
        free_s = f"\nВільних місць зараз: <b>{ev['last_free_seats']}</b>" if ev.get("last_free_seats") is not None else ""
        return f"🚏 <b>Автобус уже на платформі!</b>\n{title}\n{html.escape(st_uk.capitalize())}{free_s}"
    if ev_type == "low_seats":
        free = ev.get("last_free_seats")
        sold = ev.get("sold_seats")
        sold_s = f" (вже купили {sold})" if sold is not None else ""
        return (
            f"⚠️ <b>Залишилось мало місць!</b>\n{title}\n"
            f"Вільно лише <b>{free}</b> місць{sold_s} — час брати квиток."
        )
    return f"🔔 Оновлення по рейсу:\n{title}"


def format_user_watches(watches: list[dict], station_names: dict[str, str]) -> str:
    if not watches:
        return (
            "🔔 <b>Активних стежень немає.</b>\n\n"
            "Щоб стежити за рейсом, напиши:\n"
            "<code>/watch Луцьк 17:00</code> (повідомить, якщо залишиться ≤5 місць, рейс стане на платформу або скасується)."
        )
    lines = [f"🔔 <b>Активні стеження ({len(watches)}):</b>", ""]
    for w in watches:
        st_name = html.escape(station_names.get(w["station_id"], w["station_id"]))
        d_short = _fmt_date_short(w["dep_date"])
        free = f", вільно {w['last_free_seats']}" if w.get("last_free_seats") is not None else ""
        bus = f" · {html.escape(w['bus_model'])}" if w.get("bus_model") else ""
        lines.append(
            f"• [{st_name}] <b>{html.escape(w['destination'])}</b> — {d_short} о <b>{w['dep_time']}</b> "
            f"(№{html.escape(w['route_id'])}{bus}{free}, поріг ≤{w['low_seats_threshold']})"
        )
    return "\n".join(lines)


def format_destinations(
    items: list[DestinationInfo],
    query: str | None = None,
    station_name: str = "ЛЬВІВ 2",
) -> str:
    if query:
        header = (
            f"🔎 <b>Кінцеві пункти ({html.escape(station_name)}) за запитом "
            f"«{html.escape(query)}» ({len(items)}):</b>"
        )
    else:
        header = f"📍 <b>Усі кінцеві пункти АС {html.escape(station_name)} ({len(items)}):</b>"

    if not items:
        return header + "\n\nНічого не знайдено. Спробуй коротшу частину назви, наприклад: <code>рава</code> або <code>луцьк</code>."

    lines = [header, ""]
    for item in items:
        active_mark = f" ({item.active_on_board} на табло)" if item.active_on_board > 0 else ""
        lines.append(f"• <code>{html.escape(item.destination)}</code>{active_mark}")

    lines.append("")
    lines.append("<i>Напиши назву пункту (можна частково) + день, наприклад: <code>Луцьк пт</code></i>")
    return "\n".join(lines)


def format_collector_status(status: CollectorStatusReport) -> str:
    paused_403 = bool(status.last_error_msg and "403" in status.last_error_msg and (
        not status.last_d0_at or (status.last_error_at or "") >= status.last_d0_at
    ))
    if paused_403:
        health = "🔴 Обмеження доступу (HTTP 403 — перевірка ~раз/год)"
    elif status.last_d0_at and status.errors_24h == 0:
        health = "🟢 Працює"
    elif status.last_d0_at:
        health = "🟡 Є помилки за добу"
    else:
        health = "🔴 Ще не було успішних зборів"
    date_range = (
        f"{status.min_dep_date} .. {status.max_dep_date} ({status.days_with_data} дн.)"
        if status.min_dep_date
        else "—"
    )

    lines = [
        f"⚙️ <b>Стан збирача ({html.escape(status.station_name)}, as={html.escape(status.station_id)})</b>",
        f"Статус: <b>{health}</b>",
        "",
        f"• Поточне табло (d=0): <b>{_fmt_iso_dt_short(status.last_d0_at)}</b>"
        + (f" (табло: {html.escape(status.last_d0_board_ts)}, {status.last_d0_rows} рейсів)" if status.last_d0_board_ts else ""),
        f"• Попередня доба (d=-1): <b>{_fmt_iso_dt_short(status.last_prev_at)}</b>"
        + (f" ({status.last_prev_rows} рейсів)" if status.last_prev_at else ""),
        f"• Помилок за 24 год: <b>{status.errors_24h}</b> (з {status.total_runs_24h} запитів)",
    ]
    if status.last_error_at and status.last_error_msg:
        lines.append(
            f"• Остання помилка ({_fmt_iso_dt_short(status.last_error_at)}): "
            f"<code>{html.escape(status.last_error_msg[:140])}</code>"
        )

    lines.extend(
        [
            "",
            "<b>База даних:</b>",
            f"• Рейсів у базі: <b>{status.total_trips}</b> (зараз на табло: {status.on_board_now})",
            f"• Зрізів змін: <b>{status.total_snapshots}</b>",
            f"• Кінцевих пунктів: <b>{status.destinations_count}</b>",
            f"• Період даних: {html.escape(date_range)}",
        ]
    )
    return "\n".join(lines)



def format_prices_report(report: PricesReport) -> str:
    header = [
        f"💰 <b>Ціни: {html.escape(report.station_name)} → {html.escape(report.destination)}</b>",
    ]
    if not report.slots:
        return "\n".join(header + ["", "Немає даних про ціни для цього пункту."])

    if report.min_price is not None and report.max_price is not None:
        if abs(report.max_price - report.min_price) < 0.01:
            header.append(f"Тариф однаковий на всіх рейсах: <b>{report.min_price:.2f} грн</b>")
        else:
            header.append(
                f"Діапазон тарифів: від <b>{report.min_price:.2f}</b> до <b>{report.max_price:.2f} грн</b> "
                f"(різниця +{report.max_price - report.min_price:.2f} грн)"
            )

    lines = header
    if report.changes:
        lines.extend(["", "📈 <b>Зафіксовані зміни цін:</b>"])
        for ch in report.changes[:10]:
            arrow = "⬆️" if ch.diff > 0 else "⬇️"
            sign = "+" if ch.diff > 0 else ""
            pct = (ch.diff / ch.old_price * 100.0) if ch.old_price > 0 else 0.0
            st_p = f"[{html.escape(ch.station_name)}] " if report.is_multi_station else ""
            lines.append(
                f"• {arrow} {_fmt_iso_dt_short(ch.detected_at)} {st_p}<b>{ch.dep_time}</b> (№{html.escape(ch.route_id)}): "
                f"{ch.old_price:.0f} → <b>{ch.new_price:.0f} грн</b> ({sign}{ch.diff:.0f} грн, {sign}{pct:.1f}%)"
            )

    lines.extend(["", "<b>Тарифи по годинах відправлення:</b>"])
    for slot in report.slots:
        st_p = f"[{html.escape(slot.station_name)}] " if report.is_multi_station else ""
        mark = ""
        if report.min_price is not None and report.max_price is not None and report.max_price > report.min_price:
            if slot.price <= report.min_price + 0.01:
                mark = " 🟢"
            elif slot.price >= report.max_price - 0.01:
                mark = " 🔴"
        bus_s = f" · {html.escape(slot.bus_model)}" if slot.bus_model else ""
        car_s = f" · <i>{html.escape(slot.carrier)}</i>" if slot.carrier else ""
        lines.append(
            f"• {st_p}<b>{slot.dep_time}</b> (№{html.escape(slot.route_id)}) — "
            f"<b>{slot.price:.2f} грн</b>{mark}{bus_s}{car_s}"
        )

    return "\n".join(lines)


def format_recent_price_changes(changes: list[PriceChangeRow], station_name: str, days: int = 30) -> str:
    header = [
        f"💰 <b>Зміни тарифів ({html.escape(station_name)}) за {days} дн.:</b>",
    ]
    if not changes:
        return "\n".join(
            header
            + [
                "",
                "За цей період підвищень чи знижень цін поки не зафіксовано.",
                "<i>Щойно перевізник змінить ціну хоча б на одній годині — бот зафіксує це тут і повідомить по улюблених маршрутах.</i>",
                "",
                "Щоб глянути тарифи конкретного маршруту: <code>/prices Луцьк</code>",
            ]
        )

    lines = header + [""]
    for ch in changes[:20]:
        arrow = "⬆️" if ch.diff > 0 else "⬇️"
        sign = "+" if ch.diff > 0 else ""
        pct = (ch.diff / ch.old_price * 100.0) if ch.old_price > 0 else 0.0
        car = f" · <i>{html.escape(ch.carrier)}</i>" if ch.carrier else ""
        lines.append(
            f"• {arrow} {_fmt_iso_dt_short(ch.detected_at)} [{html.escape(ch.station_name)}] "
            f"<b>{html.escape(ch.destination)}</b> ({ch.dep_time}, №{html.escape(ch.route_id)}): "
            f"{ch.old_price:.0f} → <b>{ch.new_price:.0f} грн</b> ({sign}{ch.diff:.0f}, {sign}{pct:.1f}%){car}"
        )
    lines.extend(["", "Детальніше по маршруту: <code>/prices &lt;пункт&gt;</code>"])
    return "\n".join(lines)


def format_price_change_alert(station_name: str, ev: dict) -> str:
    diff = float(ev["diff"])
    old_p = float(ev["old_price"])
    new_p = float(ev["new_price"])
    arrow = "⬆️ Подорожчання" if diff > 0 else "⬇️ Здешевшання"
    sign = "+" if diff > 0 else ""
    pct = (diff / old_p * 100.0) if old_p > 0 else 0.0
    car = f"\nПеревізник: <i>{html.escape(ev['carrier'])}</i>" if ev.get("carrier") else ""
    return (
        f"💰 <b>{arrow} квитка!</b>\n"
        f"<b>{html.escape(station_name)} → {html.escape(ev['destination'])}</b> · "
        f"{ev['dep_time']} (№{html.escape(ev['route_id'])}){car}\n"
        f"Ціна: {old_p:.2f} → <b>{new_p:.2f} грн</b> ({sign}{diff:.2f} грн, {sign}{pct:.1f}%)"
    )


def format_digest(report: DigestReport) -> str:
    wd_name = WEEKDAY_FULL[report.weekday]
    date_str = report.target_date.strftime("%d.%m.%Y")
    header = [
        f"📰 <b>Дайджест по улюблених маршрутах</b>",
        f"🚉 {html.escape(report.station_name)} · 📅 {wd_name.capitalize()}, {date_str}",
    ]
    if not report.items:
        return "\n".join(
            header
            + [
                "",
                "У тебе ще немає улюблених маршрутів (/fav). Додай хоча б один кнопкою ⭐, щоб отримувати дайджест.",
            ]
        )

    lines = header
    for item in report.items:
        lines.append("")
        lines.append(f"📍 <b>{html.escape(item.destination)}</b> ({item.total_slots} рейсів)")
        if item.cancelled_times:
            lines.append(f"   ❌ Скасовані: <b>{', '.join(item.cancelled_times[:6])}</b>")
        if item.comfort_times:
            lines.append(f"   🚍 Комфортні авто: {', '.join(item.comfort_times)}")
        if item.busiest_times:
            busy_s = ", ".join(f"{t} (~{avg:.0f} місць)" for t, avg in item.busiest_times)
            lines.append(f"   🔥 Найбільший попит: {busy_s}")
        else:
            lines.append("   ℹ️ Статистика продажів ще накопичується")
        for ch in item.recent_price_changes:
            sign = "+" if ch.diff > 0 else ""
            lines.append(
                f"   💰 Зміна ціни ({ch.dep_time}): {ch.old_price:.0f} → <b>{ch.new_price:.0f} грн</b> ({sign}{ch.diff:.0f})"
            )

    return "\n".join(lines)

def split_telegram_message(text: str, max_len: int = 3900) -> list[str]:
    """Splits a long Telegram HTML message cleanly on newline boundaries.

    Preserves <pre>...</pre> blocks if splitting occurs inside one.
    """
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0
    in_pre = False

    for line in text.split("\n"):
        line_len = len(line) + 1
        if current_lines and current_len + line_len > max_len:
            chunk_text = "\n".join(current_lines)
            if in_pre:
                chunk_text += "</pre>"
            chunks.append(chunk_text)
            current_lines = ["<pre>" + line] if in_pre else [line]
            current_len = len(current_lines[0]) + 1
        else:
            current_lines.append(line)
            current_len += line_len

        # Track whether a <pre> tag is currently open
        opens = line.count("<pre>")
        closes = line.count("</pre>")
        if opens > closes:
            in_pre = True
        elif closes > opens:
            in_pre = False

    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks
