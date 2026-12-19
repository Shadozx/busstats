from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from datetime import date, datetime
from html import unescape

from bs4 import BeautifulSoup

TR_PATTERN = re.compile(r'<tr\s+BGCOLOR="#[ef]2f9f9"[^>]*>(.*?)</tr>', re.S | re.I)
TD_PATTERN = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
BOARD_TS_PATTERN = re.compile(
    r"по\s+состоянию\s+на:\s*<span[^>]*>\s*(?:&nbsp;|\s)*(\d{2}\.\d{2}\.\d{2}\s+\d{2}:\d{2})",
    re.S | re.I,
)
TIME_DATE_PATTERN = re.compile(r"(\d{2}:\d{2}).*?(\d{2}\.\d{2}\.\d{2})", re.S)
ROUTE_ID_PATTERN = re.compile(r"[?&]r=([^&\"'\s>]+)")
PRICE_PATTERN = re.compile(r"(\d+(?:[.,]\d+)?)")
REGULARITY_PATTERN = re.compile(r"(\d+)\s*%")
DEPARTED_PATTERN = re.compile(r"Отбыл\s+(\d{2}:\d{2})\s+(\d{2}\.\d{2}\.\d{2})", re.I)
PLATFORM_PATTERN = re.compile(
    r"На\s+платформе\s*([^\s(]*)\s*(?:\(прибыл\s+(\d{2}:\d{2})\s*\))?",
    re.I,
)
SEATS_PATTERN = re.compile(r"\b(\d+)\b")


@dataclass(frozen=True)
class ParsedTrip:
    station_id: str
    route_id: str
    dep_date: str  # YYYY-MM-DD
    dep_time: str  # HH:MM
    weekday: int  # 0=Mon .. 6=Sun
    arr_time: str | None
    origin: str
    destination: str
    destination_ru: str | None
    destination_note: str | None
    price: float | None
    bus_model: str | None
    carrier: str | None
    regularity_pct: int | None
    platform: str | None
    arrived_platform_time: str | None
    status_code: str
    status_raw: str
    actual_dep_time: str | None
    actual_dep_date: str | None
    delay_minutes: int | None
    free_seats: int | None


@dataclass(frozen=True)
class ParsedBoard:
    station_id: str
    source: str  # 'd0' or 'd-1'
    board_timestamp: str | None  # YYYY-MM-DD HH:MM
    trips: list[ParsedTrip]


def decode_bus_html(raw: bytes) -> str:
    return raw.decode("windows-1251", errors="replace")


def _clean_text(value: str) -> str:
    text = unescape(value).replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    return text


def _parse_short_date(dd_mm_yy: str) -> date:
    day, month, year_short = dd_mm_yy.split(".")
    return date(2000 + int(year_short), int(month), int(day))


def _parse_board_timestamp(html: str) -> str | None:
    match = BOARD_TS_PATTERN.search(html)
    if not match:
        return None
    raw_ts = match.group(1).strip()
    dd_mm_yy, hh_mm = raw_ts.split()
    parsed_date = _parse_short_date(dd_mm_yy)
    return f"{parsed_date.isoformat()} {hh_mm}"


def _clean_place_name(value: str) -> str:
    cleaned = _clean_text(value)
    cleaned = cleaned.rstrip("#").strip()
    return cleaned


def _clean_note(value: str) -> str | None:
    cleaned = _clean_text(value)
    cleaned = cleaned.strip("⟨⟩<>()[] ").strip()
    return cleaned or None


def _parse_route_cell(td_html: str) -> tuple[str, str, str | None, str | None, str] | None:
    """Returns (route_id, origin, destination, destination_ru, destination_note)."""
    m_route = ROUTE_ID_PATTERN.search(td_html)
    if not m_route:
        return None
    route_id = urllib.parse.unquote(m_route.group(1), encoding="windows-1251").strip()

    soup = BeautifulSoup(td_html, "html.parser")
    anchor = soup.find("a")
    if anchor is None:
        return None

    # Origin is outside the <a> tag (first pn span)
    all_pn = soup.find_all("span", class_="pn")
    anchor_pn = anchor.find("span", class_="pn")

    origin = ""
    for span in all_pn:
        if span is not anchor_pn:
            origin = _clean_place_name(span.get("data-uk") or span.get_text(" ", strip=True))
            break
    if not origin:
        # Fallback: text before <br> or '-'
        parts = _clean_text(soup.get_text(" ", strip=True)).split(" - ", 1)
        origin = _clean_place_name(parts[0]) if parts else "ЛЬВІВ"

    if anchor_pn is not None:
        dest_ru_raw = _clean_place_name(anchor_pn.get_text(" ", strip=True))
        dest_uk_raw = _clean_place_name(anchor_pn.get("data-uk") or dest_ru_raw)
        destination = dest_uk_raw
        destination_ru = dest_ru_raw if dest_ru_raw and dest_ru_raw != destination else None
    else:
        destination = _clean_place_name(anchor.get_text(" ", strip=True))
        destination_ru = None

    note_span = anchor.find("span", class_="pnr")
    destination_note = _clean_note(note_span.get_text(" ", strip=True)) if note_span else None

    # If fallback destination accidentally contained the note, strip it
    if destination_note and destination.endswith(destination_note):
        destination = destination[: -len(destination_note)].strip(" ⟨⟩#")

    if not destination:
        return None

    return route_id, origin, destination, destination_ru, destination_note


def _parse_bus_cell(td_html: str) -> tuple[int | None, str | None, str | None]:
    soup = BeautifulSoup(td_html, "html.parser")
    full_text = _clean_text(soup.get_text(" ", strip=True))
    m_reg = REGULARITY_PATTERN.search(full_text)
    regularity = int(m_reg.group(1)) if m_reg else None

    bus_model: str | None = None
    for a in soup.find_all("a"):
        href = a.get("href") or ""
        if "tablo.pl" in href:
            bus_model = _clean_text(a.get_text(" ", strip=True)) or None
            break

    font = soup.find("font")
    carrier = _clean_text(font.get_text(" ", strip=True)) if font else None
    if carrier == "":
        carrier = None

    return regularity, bus_model, carrier


def _parse_status_cell(
    td_html: str, dep_date_obj: date, dep_time: str
) -> tuple[str, str, str | None, str | None, str | None, str | None, int | None]:
    """Returns (status_code, status_raw, platform, arrived_platform_time, actual_dep_time, actual_dep_date, delay_minutes)."""
    soup = BeautifulSoup(td_html, "html.parser")
    status_raw = _clean_text(soup.get_text(" ", strip=True))
    lower = status_raw.lower()

    platform: str | None = None
    arrived_platform_time: str | None = None
    actual_dep_time: str | None = None
    actual_dep_date: str | None = None
    delay_minutes: int | None = None

    m_dep = DEPARTED_PATTERN.search(status_raw)
    if m_dep:
        status_code = "departed"
        actual_dep_time = m_dep.group(1)
        act_date_obj = _parse_short_date(m_dep.group(2))
        actual_dep_date = act_date_obj.isoformat()

        sched_dt = datetime.strptime(f"{dep_date_obj.isoformat()} {dep_time}", "%Y-%m-%d %H:%M")
        actual_dt = datetime.strptime(f"{actual_dep_date} {actual_dep_time}", "%Y-%m-%d %H:%M")
        delay_minutes = int((actual_dt - sched_dt).total_seconds() // 60)
    elif "отмен" in lower:
        status_code = "cancelled"
    elif "временно не курсирует" in lower or "не курсирует" in lower:
        status_code = "suspended"
    elif "на платформе" in lower:
        status_code = "at_platform"
        m_plat = PLATFORM_PATTERN.search(status_raw)
        if m_plat:
            plat = m_plat.group(1).strip()
            if plat and not plat.startswith("("):
                platform = plat
            if m_plat.group(2):
                arrived_platform_time = m_plat.group(2)
    elif "в продаже" in lower:
        status_code = "on_sale"
    else:
        status_code = "other"

    return (
        status_code,
        status_raw,
        platform,
        arrived_platform_time,
        actual_dep_time,
        actual_dep_date,
        delay_minutes,
    )


def _parse_seats_cell(td_html: str) -> int | None:
    soup = BeautifulSoup(td_html, "html.parser")
    text = _clean_text(soup.get_text(" ", strip=True))
    if not text:
        return None
    m = SEATS_PATTERN.search(text)
    return int(m.group(1)) if m else None


def parse_tablo_html(html: str, station_id: str, source: str) -> ParsedBoard:
    board_timestamp = _parse_board_timestamp(html)
    trips: list[ParsedTrip] = []

    for row_match in TR_PATTERN.finditer(html):
        row_html = row_match.group(1)
        tds = TD_PATTERN.findall(row_html)
        if len(tds) < 7:
            continue

        # Column 0: Departure time & date
        col0_text = _clean_text(BeautifulSoup(tds[0], "html.parser").get_text(" ", strip=True))
        m_dt = TIME_DATE_PATTERN.search(col0_text)
        if not m_dt:
            continue
        dep_time = m_dt.group(1)
        dep_date_obj = _parse_short_date(m_dt.group(2))
        dep_date_iso = dep_date_obj.isoformat()

        # Column 1: Origin, Destination, Route ID
        route_info = _parse_route_cell(tds[1])
        if route_info is None:
            continue
        route_id, origin, destination, destination_ru, destination_note = route_info

        # Column 2: Arrival time
        arr_text = _clean_text(BeautifulSoup(tds[2], "html.parser").get_text(" ", strip=True))
        arr_time = arr_text if re.fullmatch(r"\d{2}:\d{2}", arr_text) else None

        # Column 3: Price
        price_text = _clean_text(BeautifulSoup(tds[3], "html.parser").get_text(" ", strip=True))
        m_price = PRICE_PATTERN.search(price_text)
        price = float(m_price.group(1).replace(",", ".")) if m_price else None

        # Column 4: Regularity %, bus model, carrier
        regularity_pct, bus_model, carrier = _parse_bus_cell(tds[4])

        # Column 5: Status
        (
            status_code,
            status_raw,
            platform,
            arrived_platform_time,
            actual_dep_time,
            actual_dep_date,
            delay_minutes,
        ) = _parse_status_cell(tds[5], dep_date_obj, dep_time)

        # Column 6: Free seats
        free_seats = _parse_seats_cell(tds[6])

        trips.append(
            ParsedTrip(
                station_id=station_id,
                route_id=route_id,
                dep_date=dep_date_iso,
                dep_time=dep_time,
                weekday=dep_date_obj.weekday(),
                arr_time=arr_time,
                origin=origin,
                destination=destination,
                destination_ru=destination_ru,
                destination_note=destination_note,
                price=price,
                bus_model=bus_model,
                carrier=carrier,
                regularity_pct=regularity_pct,
                platform=platform,
                arrived_platform_time=arrived_platform_time,
                status_code=status_code,
                status_raw=status_raw,
                actual_dep_time=actual_dep_time,
                actual_dep_date=actual_dep_date,
                delay_minutes=delay_minutes,
                free_seats=free_seats,
            )
        )

    return ParsedBoard(
        station_id=station_id,
        source=source,
        board_timestamp=board_timestamp,
        trips=trips,
    )
