from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
from datetime import date, datetime, timedelta

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from busstats.analytics import AnalyticsService, DestinationInfo, LiveTripRow
from busstats.charts import render_destination_chart
from busstats.collector import is_in_quiet_hours
from busstats.config import Config, StationConfig
from busstats.db import Database
from busstats.formatting import (
    WEEKDAY_SHORT,
    ParsedDaySpec,
    format_best_trips,
    format_buses_report,
    format_collector_status,
    format_day_forecast,
    format_destinations,
    format_digest,
    format_history,
    format_live_board,
    format_prices_report,
    format_recent_price_changes,
    format_sales_trend,
    format_station_top,
    format_user_watches,
    format_weekly_matrix,
    split_destination_and_day,
    split_destination_and_days_count,
    split_destination_and_time,
    split_telegram_message,
)
from busstats.maintenance import send_db_backup_to_chat

logger = logging.getLogger(__name__)


def _build_help_text(selected: tuple[StationConfig, ...], all_stations: tuple[StationConfig, ...]) -> str:
    names = ", ".join(html.escape(s.station_name) for s in selected)
    multi_hint = (
        "\n• <code>/station</code> — обрати одну або кілька станцій одночасно."
        if len(all_stations) > 1
        else "\n• <code>/station</code> — поточна автостанція."
    )
    return f"""<b>🚌 Статистика і прогноз рейсів</b>
Обрані станції: <b>{names}</b>

<b>Основні команди:</b>
• <code>/day Луцьк пт</code> — прогноз на день (середнє, мін–макс, % заповнення, модель автобуса, % скасувань, вільні місця зараз).
  Дату можна вказати як: <code>сьогодні</code>, <code>завтра</code>, <code>25.12</code> або <code>пн</code>..<code>нд</code>.
• <code>/best Луцьк пт</code> — підбір найкращих рейсів (найвільніші, найнадійніші, комфортні автобуси).
• <code>/now Луцьк</code> — рейси на табло просто зараз (вільні місця, скільки купили, ціна, статус та індикатор ризику розпродажу 🟢/🟡/🔴).
• <code>/watch Луцьк 17:00</code> (або <code>/watch Луцьк</code>) — стежити за рейсом (повідомить, якщо ≤5 місць, платформа або скасування). <code>/watches</code> — список стежень.
• <code>/buses Луцьк</code> — які автобуси й перевізники їздять по годинах (щоб оминати старі).
• <code>/prices</code> або <code>/prices Луцьк</code> — тарифи по годинах та історія підвищень/знижень цін.
• <code>/digest</code> — дайджест по улюблених маршрутах і налаштування щоденної розсилки.
• <code>/chart Луцьк</code> — графік завантаженості картинкою (PNG).
• <code>/top</code> — топ напрямків, пікові години та надійність перевізників по станції.
• <code>/history Луцьк</code> або <code>/history Луцьк 14</code> — історія рейсів за N днів.
• <code>/week Луцьк</code> — таблиця «день тижня × час відправлення» із середніми продажами.
• <code>/trend Луцьк</code> або <code>/trend Луцьк 17:00</code> — за скільки годин розкуповують квитки.
• <code>/export Луцьк 30</code> — вивантажити таблицю CSV для Excel.
• <code>/fav</code> — твої улюблені маршрути в один клік.
• <code>/routes</code> або <code>/routes рава</code> — список кінцевих пунктів.{multi_hint}
• <code>/status</code> — стан збирача, помилки за добу та обсяг бази.
• <code>/backup</code> — завантажити резервну копію бази (<code>.db.gz</code>).

<b>Швидкий ввід без команд:</b>
• Напиши <code>Луцьк пт</code> або <code>Рава завтра</code> → одразу отримаєш прогноз на день.
• Напиши просто <code>рава</code> → покаже поточне табло та кнопки переходу."""


BTN_FAV = "⭐ Улюблені"
BTN_WATCHES = "🔔 Стеження"
BTN_DIGEST = "📰 Дайджест"
BTN_PRICES = "💰 Ціни"
BTN_TOP = "🔥 Топ"
BTN_STATIONS = "🚉 Станції"
BTN_STATUS = "⚙️ Статус"
BTN_HELP = "❓ Довідка"


def _main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_FAV), KeyboardButton(text=BTN_WATCHES), KeyboardButton(text=BTN_DIGEST)],
            [KeyboardButton(text=BTN_PRICES), KeyboardButton(text=BTN_TOP), KeyboardButton(text=BTN_STATIONS)],
            [KeyboardButton(text=BTN_STATUS), KeyboardButton(text=BTN_HELP)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def _digest_settings_keyboard(current: dict | None) -> InlineKeyboardMarkup:
    enabled = bool(current and current.get("enabled"))
    hour = int(current["hour"]) if current else 7
    for_tom = bool(current and current.get("for_tomorrow"))
    morn_mark = "✅ " if (enabled and hour == 7 and not for_tom) else ""
    eve_mark = "✅ " if (enabled and hour == 21 and for_tom) else ""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📰 Показати на сьогодні", callback_data="dg:now:0"),
                InlineKeyboardButton(text="📅 На завтра", callback_data="dg:now:1"),
            ],
            [
                InlineKeyboardButton(
                    text=f"{morn_mark}🌅 Щодня о 07:30 (на сьогодні)",
                    callback_data="dg:set:7:30:0",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"{eve_mark}🌙 Щодня о 21:00 (на завтра)",
                    callback_data="dg:set:21:0:1",
                )
            ],
            [
                InlineKeyboardButton(text="❌ Вимкнути розсилку", callback_data="dg:off:0"),
            ],
        ]
    )


def _digest_settings_text(current: dict | None, fav_count: int) -> str:
    if current and current.get("enabled"):
        day_lbl = "на завтра" if current.get("for_tomorrow") else "на сьогодні"
        sched = f"🟢 <b>Увімкнено</b> — щодня о <b>{int(current['hour']):02d}:{int(current['minute']):02d}</b> ({day_lbl})"
    else:
        sched = "⚪ <b>Вимкнено</b>"
    return (
        f"📰 <b>Щоденний дайджест по улюблених маршрутах</b>\n"
        f"Розсилка: {sched}\n"
        f"Улюблених маршрутів: <b>{fav_count}</b> (/fav)\n\n"
        "Обери дію або час автоматичної розсилки:"
    )


def _dest_hash(destination: str) -> str:
    return hashlib.sha1(destination.encode("utf-8")).hexdigest()[:10]


def _resolve_hash(analytics: AnalyticsService, h: str, fallback_all: AnalyticsService | None = None) -> str | None:
    for item in analytics.list_destinations():
        if _dest_hash(item.destination) == h:
            return item.destination
    if fallback_all is not None:
        for item in fallback_all.list_destinations():
            if _dest_hash(item.destination) == h:
                return item.destination
    return None


def _day_keyboard(
    destination: str,
    is_fav: bool,
    active_weekday: int | None = None,
) -> InlineKeyboardMarkup:
    dh = _dest_hash(destination)
    wd_row = [
        InlineKeyboardButton(
            text=(f"•{WEEKDAY_SHORT[i]}•" if i == active_weekday else WEEKDAY_SHORT[i]),
            callback_data=f"day:{dh}:{i}",
        )
        for i in range(7)
    ]
    nav_row1 = [
        InlineKeyboardButton(text="🚌 Зараз", callback_data=f"now:{dh}"),
        InlineKeyboardButton(text="🏆 Найкращі", callback_data=f"best:{dh}"),
        InlineKeyboardButton(text="🖼 Графік", callback_data=f"ch:{dh}"),
    ]
    nav_row2 = [
        InlineKeyboardButton(text="📊 Тиждень", callback_data=f"week:{dh}"),
        InlineKeyboardButton(text="🚍 Автобуси", callback_data=f"bus:{dh}"),
        InlineKeyboardButton(text="📜 Історія", callback_data=f"hist:{dh}:14"),
    ]
    nav_row3 = [
        InlineKeyboardButton(text="📈 Динаміка", callback_data=f"tr:{dh}"),
        InlineKeyboardButton(text="🔔 Стежити", callback_data=f"wpick:{dh}"),
        InlineKeyboardButton(
            text=("★ Улюблений" if is_fav else "⭐ В улюблені"),
            callback_data=f"fav:{dh}",
        ),
    ]
    return InlineKeyboardMarkup(inline_keyboard=[wd_row, nav_row1, nav_row2, nav_row3])


def _dest_actions_keyboard(destination: str, today_wd: int, is_fav: bool) -> InlineKeyboardMarkup:
    dh = _dest_hash(destination)
    tomorrow_wd = (today_wd + 1) % 7
    row1 = [
        InlineKeyboardButton(text="🔮 Сьогодні", callback_data=f"day:{dh}:{today_wd}"),
        InlineKeyboardButton(text="📅 Завтра", callback_data=f"day:{dh}:{tomorrow_wd}"),
        InlineKeyboardButton(text="🏆 Найкращі", callback_data=f"best:{dh}"),
    ]
    row2 = [
        InlineKeyboardButton(text="📊 Тиждень", callback_data=f"week:{dh}"),
        InlineKeyboardButton(text="🖼 Графік", callback_data=f"ch:{dh}"),
        InlineKeyboardButton(text="🚍 Автобуси", callback_data=f"bus:{dh}"),
    ]
    row3 = [
        InlineKeyboardButton(text="📜 Історія", callback_data=f"hist:{dh}:14"),
        InlineKeyboardButton(text="📈 Динаміка", callback_data=f"tr:{dh}"),
        InlineKeyboardButton(text="🔔 Стежити", callback_data=f"wpick:{dh}"),
    ]
    row4 = [
        InlineKeyboardButton(text="🚌 Зараз", callback_data=f"now:{dh}"),
        InlineKeyboardButton(text="💰 Ціни", callback_data=f"pr:{dh}"),
        InlineKeyboardButton(
            text=("★ В улюблених" if is_fav else "⭐ В улюблені"),
            callback_data=f"fav:{dh}",
        ),
    ]
    return InlineKeyboardMarkup(inline_keyboard=[row1, row2, row3, row4])


def _watch_trip_picker_keyboard(
    trips: list[LiveTripRow],
    is_multi_station: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for t in trips[:10]:
        d_short = date.fromisoformat(t.dep_date).strftime("%d.%m")
        st_tag = f"[{t.station_name}] " if is_multi_station else ""
        free_s = f" · {t.last_free_seats} віл." if t.last_free_seats is not None else ""
        bus_s = f" · {t.bus_model}" if t.bus_model else ""
        label = f"🔔 {st_tag}{d_short} {t.dep_time}{bus_s}{free_s}"
        # Compact callback: wadd:<station_id>:<YYYYMMDD>:<HHMM>:<route_id> (always < 64 bytes)
        d_compact = t.dep_date.replace("-", "")
        tm_compact = t.dep_time.replace(":", "")
        cb = f"wadd:{t.station_id}:{d_compact}:{tm_compact}:{t.route_id}"
        if len(cb.encode("utf-8")) <= 64:
            rows.append([InlineKeyboardButton(text=label[:60], callback_data=cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _watches_cancel_keyboard(watches: list[dict]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for w in watches[:12]:
        d_short = date.fromisoformat(w["dep_date"]).strftime("%d.%m")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"❌ Прибрати: {w['destination']} {d_short} {w['dep_time']}",
                    callback_data=f"wdel:{w['id']}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _pick_destination_keyboard(
    matches: list[DestinationInfo], action: str, extra: str = ""
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in matches[:12]:
        dh = _dest_hash(item.destination)
        cb = f"{action}:{dh}:{extra}" if extra else f"{action}:{dh}"
        label = item.destination
        if item.active_on_board > 0:
            label += f" ({item.active_on_board})"
        rows.append([InlineKeyboardButton(text=label, callback_data=cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _favorites_keyboard(favorites: list[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for dest in favorites[:20]:
        dh = _dest_hash(dest)
        rows.append(
            [
                InlineKeyboardButton(text=f"🚌 {dest}", callback_data=f"now:{dh}"),
                InlineKeyboardButton(text="🔮 Прогноз", callback_data=f"day:{dh}"),
                InlineKeyboardButton(text="🚍 Автобуси", callback_data=f"bus:{dh}"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _station_picker_keyboard(
    stations: tuple[StationConfig, ...],
    selected_ids: set[str],
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for st in stations:
        checked = st.station_id in selected_ids
        prefix = "✅ " if checked else "⬜ "
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{prefix}{st.station_name} ({st.station_id})",
                    callback_data=f"st_t:{st.station_id}",
                )
            ]
        )
    all_selected = len(selected_ids) == len(stations)
    rows.append(
        [
            InlineKeyboardButton(
                text=("✅ 🌐 Усі станції" if all_selected else "🌐 Обрати всі станції"),
                callback_data="st_all:1",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _station_picker_text(selected: tuple[StationConfig, ...]) -> str:
    names = ", ".join(f"<b>{html.escape(s.station_name)}</b>" for s in selected)
    return (
        f"🚉 Обрані станції ({len(selected)}): {names}\n"
        "Натискай, щоб увімкнути або вимкнути потрібні автостанції:"
    )


def _safe_filename_slug(text: str) -> str:
    slug = re.sub(r"[^\w\-]+", "_", text, flags=re.U).strip("_")
    return slug[:40] or "export"


def format_runtime_settings(config: Config, now: datetime) -> str:
    d0_min = config.poll_interval_seconds / 60.0
    d1_min = config.prev_day_interval_seconds / 60.0
    d0_s = f"{d0_min:.0f}" if d0_min.is_integer() else f"{d0_min:.1f}"
    d1_s = f"{d1_min:.0f}" if d1_min.is_integer() else f"{d1_min:.1f}"

    if config.quiet_hours_start == config.quiet_hours_end:
        quiet_str = "вимкнено (24/7)"
    else:
        q_mode = (
            "повна пауза"
            if config.night_poll_interval_seconds <= 0
            else f"раз на {config.night_poll_interval_seconds // 60} хв"
        )
        in_quiet = is_in_quiet_hours(now.hour, config.quiet_hours_start, config.quiet_hours_end)
        now_state = "🌙 зараз спить" if in_quiet else "☀️ зараз активний"
        quiet_str = (
            f"{config.quiet_hours_start:02d}:00–{config.quiet_hours_end:02d}:00 "
            f"({q_mode}) · {now_state}"
        )

    if config.admin_chat_id is not None and config.backup_hour >= 0:
        backup_str = f"щодня о {config.backup_hour:02d}:30 (Telegram)"
    else:
        backup_str = "вимкнено"

    access_str = (
        f"обмежено ({len(config.allowed_user_ids)} кор.)"
        if config.allowed_user_ids
        else "відкритий"
    )

    lines = [
        "",
        "⚙️ <b>Поточні налаштування запуску:</b>",
        f"• Інтервали: d0 ~{d0_s} хв (±{config.poll_jitter_percent}%) · d-1 ~{d1_s} хв · пауза ≥{config.min_request_delay_seconds} с",
        f"• Тихі години: {quiet_str}",
        f"• Авто-бекап: {backup_str}",
        f"• Історія прогнозу: {config.forecast_lookback_days} дн. · Логи: {config.log_retention_days} дн. · {html.escape(config.timezone_name)}",
        f"• Доступ до бота: {access_str}",
    ]
    return "\n".join(lines)


async def _send_chunks(
    message: Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    chunks = split_telegram_message(text)
    for idx, chunk in enumerate(chunks):
        kb = reply_markup if idx == len(chunks) - 1 else None
        await message.answer(chunk, reply_markup=kb)


def create_bot_and_dispatcher(config: Config, db: Database) -> tuple[Bot, Dispatcher]:
    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    router = Router()

    stations_by_id: dict[str, StationConfig] = {st.station_id: st for st in config.stations}
    primary_station_id = config.stations[0].station_id

    single_analytics: dict[str, AnalyticsService] = {
        st.station_id: AnalyticsService(
            db=db,
            station_id=st.station_id,
            station_name=st.station_name,
            tz=config.tz,
            lookback_days=config.forecast_lookback_days,
            include_legacy_runs=(st.station_id == primary_station_id),
        )
        for st in config.stations
    }

    all_stations_analytics = AnalyticsService(
        db=db,
        station_id=primary_station_id,
        station_name=config.stations[0].station_name,
        tz=config.tz,
        lookback_days=config.forecast_lookback_days,
        include_legacy_runs=True,
        stations=config.stations,
    )

    def _is_allowed(user_id: int | None) -> bool:
        if not config.allowed_user_ids:
            return True
        return user_id in config.allowed_user_ids

    def _is_admin(user_id: int | None) -> bool:
        if user_id is None:
            return False
        if config.admin_chat_id is not None:
            return user_id == config.admin_chat_id
        if config.allowed_user_ids:
            return user_id in config.allowed_user_ids
        return True

    def _user_selected_stations(user_id: int | None) -> tuple[StationConfig, ...]:
        if user_id is None:
            return (config.stations[0],)
        saved_ids = db.get_user_stations(user_id)
        if not saved_ids:
            return (config.stations[0],)
        if "ALL" in saved_ids:
            return config.stations
        valid = [stations_by_id[sid] for sid in saved_ids if sid in stations_by_id]
        return tuple(valid) if valid else (config.stations[0],)

    def _user_analytics(user_id: int | None) -> AnalyticsService:
        selected = _user_selected_stations(user_id)
        if len(selected) == 1:
            return single_analytics[selected[0].station_id]
        return AnalyticsService(
            db=db,
            station_id=selected[0].station_id,
            station_name=selected[0].station_name,
            tz=config.tz,
            lookback_days=config.forecast_lookback_days,
            include_legacy_runs=any(s.station_id == primary_station_id for s in selected),
            stations=selected,
        )

    def _is_fav(user_id: int | None, destination: str) -> bool:
        return db.is_favorite(user_id, destination) if user_id is not None else False

    def _log_request(message: Message) -> None:
        user = message.from_user
        uid = user.id if user else 0
        uname = (
            f"@{user.username}"
            if (user and user.username)
            else (user.full_name if user else "unknown")
        )
        logger.info("TG message from %s (%s): %r", uid, uname, (message.text or "")[:120])

    def _today() -> date:
        return datetime.now(config.tz).date()

    async def _resolve_or_ask(
        message: Message,
        analytics: AnalyticsService,
        query: str,
        action: str,
        extra: str = "",
    ) -> str | None:
        if not query.strip():
            await message.answer(
                "Вкажи назву пункту (можна частково), наприклад: <code>Луцьк</code> або <code>рава</code>.\n"
                "Усі пункти: /routes"
            )
            return None

        matches = analytics.list_destinations(query)
        if not matches:
            await message.answer(
                f"Не знайшов пункт за запитом «<b>{html.escape(query)}</b>» ({html.escape(analytics.station_name)}).\n"
                "Перевір список пунктів командою /routes або обери станції через /station."
            )
            return None

        if len(matches) == 1:
            return matches[0].destination

        kb = _pick_destination_keyboard(matches, action=action, extra=extra)
        more_note = (
            f"\n<i>Показано перші 12 з {len(matches)} збігів.</i>" if len(matches) > 12 else ""
        )
        await message.answer(
            f"Знайдено кілька пунктів для «<b>{html.escape(query)}</b>». Обери потрібний:{more_note}",
            reply_markup=kb,
        )
        return None

    async def _handle_day_request(
        message: Message,
        user_id: int | None,
        analytics: AnalyticsService,
        raw_args: str,
    ) -> None:
        today = _today()
        dest_query, day_spec = split_destination_and_day(raw_args, today)
        if day_spec is None:
            day_spec = ParsedDaySpec(target_date=today, weekday=today.weekday())

        extra = (
            f"d={day_spec.target_date.isoformat()}"
            if day_spec.target_date is not None
            else str(day_spec.weekday if day_spec.weekday is not None else today.weekday())
        )
        destination = await _resolve_or_ask(message, analytics, dest_query, action="day", extra=extra)
        if destination is None:
            return

        report = analytics.get_day_forecast(
            destination,
            target_date=day_spec.target_date,
            weekday=day_spec.weekday,
        )
        await _send_chunks(
            message,
            format_day_forecast(report),
            reply_markup=_day_keyboard(
                destination, is_fav=_is_fav(user_id, destination), active_weekday=report.weekday
            ),
        )

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        await message.answer(
            _build_help_text(_user_selected_stations(uid), config.stations),
            reply_markup=_main_reply_keyboard(),
        )

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        await message.answer(
            _build_help_text(_user_selected_stations(uid), config.stations),
            reply_markup=_main_reply_keyboard(),
        )

    @router.message(Command("station", "stations"))
    async def cmd_station(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        selected = _user_selected_stations(uid)
        if len(config.stations) == 1:
            st = selected[0]
            await message.answer(
                f"🚉 Зараз налаштована одна станція: <b>{html.escape(st.station_name)}</b> "
                f"(<code>{st.station_id}</code>).\n\n"
                "Щоб додати інші станції, вкажи їх у <code>.env</code> через <code>STATIONS</code>."
            )
            return

        selected_ids = {s.station_id for s in selected}
        await message.answer(
            _station_picker_text(selected),
            reply_markup=_station_picker_keyboard(config.stations, selected_ids),
        )

    @router.message(Command("fav", "favorites"))
    async def cmd_fav(message: Message, command: CommandObject | None = None) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid) or uid is None:
            return
        _log_request(message)
        query = (command.args or "").strip() if command is not None else ""
        if query:
            analytics = _user_analytics(uid)
            destination = await _resolve_or_ask(message, analytics, query, action="favcmd")
            if destination is None:
                return
            now_iso = datetime.now(config.tz).replace(microsecond=0).isoformat()
            added = db.toggle_favorite(uid, destination, now_iso)
            favs = db.get_user_favorites(uid)
            status_line = (
                f"⭐ <b>{html.escape(destination)}</b> додано в улюблені!"
                if added
                else f"🗑 <b>{html.escape(destination)}</b> прибрано з улюблених."
            )
            if favs:
                await message.answer(
                    f"{status_line}\n\n⭐ <b>Твої улюблені напрямки ({len(favs)}):</b>\nОбери дію в один клік:",
                    reply_markup=_favorites_keyboard(favs),
                )
            else:
                await message.answer(status_line)
            return

        favs = db.get_user_favorites(uid)
        if not favs:
            await message.answer(
                "⭐ У тебе ще немає улюблених маршрутів.\n"
                "Напиши <code>/fav Луцьк</code> (або відкрий будь-який напрямок і натисни кнопку <b>«⭐ В улюблені»</b>)."
            )
            return
        await message.answer(
            f"⭐ <b>Твої улюблені напрямки ({len(favs)}):</b>\nОбери дію в один клік:",
            reply_markup=_favorites_keyboard(favs),
        )

    @router.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        selected = _user_selected_stations(uid)
        primary = selected[0]
        status = single_analytics[primary.station_id].get_collector_status()
        text = format_collector_status(status)

        if len(config.stations) > 1:
            extra_lines = ["", "<b>Інші налаштовані станції:</b>"]
            for st in config.stations:
                if st.station_id == primary.station_id:
                    continue
                other = single_analytics[st.station_id].get_collector_status()
                icon = (
                    "🟢"
                    if other.last_d0_at and other.errors_24h == 0
                    else ("🟡" if other.last_d0_at else "🔴")
                )
                extra_lines.append(
                    f"• {icon} <b>{html.escape(st.station_name)}</b> ({st.station_id}): "
                    f"{other.total_trips} рейсів, на табло {other.on_board_now}, помилок/24г: {other.errors_24h}"
                )
            text += "\n" + "\n".join(extra_lines)

        text += format_runtime_settings(config, datetime.now(config.tz))
        await _send_chunks(message, text)

    @router.message(Command("backup"))
    async def cmd_backup(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        if not _is_admin(uid):
            await message.answer("Команда /backup доступна тільки адміністратору бота.")
            return
        await send_db_backup_to_chat(bot, message.chat.id, db, datetime.now(config.tz))

    @router.message(Command("routes"))
    async def cmd_routes(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        analytics = _user_analytics(uid)
        query = (command.args or "").strip() or None
        items = analytics.list_destinations(query)
        kb = (
            _pick_destination_keyboard(items, action="now")
            if query and 1 <= len(items) <= 12
            else None
        )
        await _send_chunks(
            message,
            format_destinations(items, query=query, station_name=analytics.station_name),
            reply_markup=kb,
        )

    @router.message(Command("day", "forecast", "prognoz"))
    async def cmd_day(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        raw_args = (command.args or "").strip()
        if not raw_args:
            await message.answer(
                "Приклад: <code>/day Луцьк пт</code>, <code>/day Рава завтра</code>, <code>/day Броди 25.12</code>"
            )
            return
        await _handle_day_request(message, uid, _user_analytics(uid), raw_args)

    @router.message(Command("now"))
    async def cmd_now(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        analytics = _user_analytics(uid)
        query = (command.args or "").strip()
        destination = await _resolve_or_ask(message, analytics, query, action="now")
        if destination is None:
            return
        report = analytics.get_live_board(destination)
        await _send_chunks(
            message,
            format_live_board(report),
            reply_markup=_dest_actions_keyboard(destination, _today().weekday(), _is_fav(uid, destination)),
        )

    @router.message(Command("buses", "bus"))
    async def cmd_buses(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        analytics = _user_analytics(uid)
        query = (command.args or "").strip()
        destination = await _resolve_or_ask(message, analytics, query, action="bus")
        if destination is None:
            return
        report = analytics.get_buses_report(destination)
        await _send_chunks(
            message,
            format_buses_report(report),
            reply_markup=_dest_actions_keyboard(destination, _today().weekday(), _is_fav(uid, destination)),
        )

    @router.message(Command("trend"))
    async def cmd_trend(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        raw_args = (command.args or "").strip()
        if not raw_args:
            await message.answer("Приклад: <code>/trend Луцьк</code> або <code>/trend Луцьк 17:00</code>")
            return
        analytics = _user_analytics(uid)
        dest_query, dep_time = split_destination_and_time(raw_args)
        destination = await _resolve_or_ask(
            message, analytics, dest_query, action="tr", extra=dep_time or ""
        )
        if destination is None:
            return
        report = analytics.get_sales_trend(destination, dep_time=dep_time)
        await _send_chunks(
            message,
            format_sales_trend(report),
            reply_markup=_dest_actions_keyboard(destination, _today().weekday(), _is_fav(uid, destination)),
        )

    @router.message(Command("export"))
    async def cmd_export(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        raw_args = (command.args or "").strip()
        if not raw_args:
            await message.answer("Приклад: <code>/export Луцьк</code> або <code>/export Луцьк 30</code>")
            return
        analytics = _user_analytics(uid)
        dest_query, days = split_destination_and_days_count(raw_args, default_days=30)
        destination = await _resolve_or_ask(message, analytics, dest_query, action="exp", extra=str(days))
        if destination is None:
            return
        csv_bytes, row_count = analytics.export_csv(destination, days=days)
        if row_count == 0:
            await message.answer(f"За останні {days} дн. немає записів для <b>{html.escape(destination)}</b>.")
            return
        fname = f"busstats_{_safe_filename_slug(destination)}_{days}d.csv"
        doc = BufferedInputFile(csv_bytes, filename=fname)
        await message.answer_document(
            document=doc,
            caption=(
                f"📄 <b>Експорт: {html.escape(analytics.station_name)} → {html.escape(destination)}</b>\n"
                f"Період: {days} дн. · рядків: <b>{row_count}</b> (відкривається в Excel / Google Sheets)"
            ),
        )

    @router.message(Command("history"))
    async def cmd_history(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        raw_args = (command.args or "").strip()
        if not raw_args:
            await message.answer("Приклад: <code>/history Луцьк</code> або <code>/history Луцьк 14</code>")
            return
        analytics = _user_analytics(uid)
        dest_query, days = split_destination_and_days_count(raw_args, default_days=14)
        destination = await _resolve_or_ask(message, analytics, dest_query, action="hist", extra=str(days))
        if destination is None:
            return
        report = analytics.get_history(destination, days=days)
        await _send_chunks(
            message,
            format_history(report),
            reply_markup=_dest_actions_keyboard(destination, _today().weekday(), _is_fav(uid, destination)),
        )

    @router.message(Command("week"))
    async def cmd_week(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        analytics = _user_analytics(uid)
        query = (command.args or "").strip()
        destination = await _resolve_or_ask(message, analytics, query, action="week")
        if destination is None:
            return
        report = analytics.get_weekly_matrix(destination)
        await _send_chunks(
            message,
            format_weekly_matrix(report),
            reply_markup=_day_keyboard(destination, is_fav=_is_fav(uid, destination)),
        )

    @router.message(Command("best"))
    async def cmd_best(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        raw_args = (command.args or "").strip()
        if not raw_args:
            await message.answer("Приклад: <code>/best Луцьк пт</code> або <code>/best Рава завтра</code>")
            return
        analytics = _user_analytics(uid)
        today = _today()
        dest_query, day_spec = split_destination_and_day(raw_args, today)
        if day_spec is None:
            day_spec = ParsedDaySpec(target_date=today, weekday=today.weekday())
        extra = (
            f"d={day_spec.target_date.isoformat()}"
            if day_spec.target_date is not None
            else str(day_spec.weekday if day_spec.weekday is not None else today.weekday())
        )
        destination = await _resolve_or_ask(message, analytics, dest_query, action="best", extra=extra)
        if destination is None:
            return
        report = analytics.get_best_trips(
            destination, target_date=day_spec.target_date, weekday=day_spec.weekday
        )
        await _send_chunks(
            message,
            format_best_trips(report),
            reply_markup=_day_keyboard(
                destination, is_fav=_is_fav(uid, destination), active_weekday=report.weekday
            ),
        )

    @router.message(Command("top"))
    async def cmd_top(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        raw = (command.args or "").strip()
        days = max(1, min(365, int(raw))) if raw.isdigit() else 30
        analytics = _user_analytics(uid)
        report = analytics.get_station_top(days=days)
        await _send_chunks(message, format_station_top(report))

    async def _send_chart_for_destination(
        target_msg: Message,
        user_id: int | None,
        analytics: AnalyticsService,
        destination: str,
    ) -> None:
        matrix = analytics.get_weekly_matrix(destination)
        live = analytics.get_live_board(destination)
        rendered = await asyncio.to_thread(render_destination_chart, matrix, live)
        if rendered is None:
            await target_msg.answer(
                f"Недостатньо даних для побудови графіка для <b>{html.escape(destination)}</b>."
            )
            return
        png_bytes, mode = rendered
        caption = (
            f"🖼 <b>Теплова карта попиту: {html.escape(analytics.station_name)} → {html.escape(destination)}</b>"
            if mode == "heatmap"
            else f"🖼 <b>Заповненість найближчих рейсів: {html.escape(analytics.station_name)} → {html.escape(destination)}</b>\n"
            "<i>(Коли накопичиться історія за кілька днів, тут автоматично будуватиметься теплова карта по днях тижня.)</i>"
        )
        photo = BufferedInputFile(png_bytes, filename=f"chart_{_safe_filename_slug(destination)}.png")
        await target_msg.answer_photo(
            photo=photo,
            caption=caption,
            reply_markup=_dest_actions_keyboard(
                destination, _today().weekday(), _is_fav(user_id, destination)
            ),
        )

    @router.message(Command("chart", "graph"))
    async def cmd_chart(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        query = (command.args or "").strip()
        analytics = _user_analytics(uid)
        destination = await _resolve_or_ask(message, analytics, query, action="ch")
        if destination is None:
            return
        await _send_chart_for_destination(message, uid, analytics, destination)

    async def _activate_watch_for_trip(
        target_msg: Message,
        user_id: int,
        trip: LiveTripRow,
    ) -> None:
        now_iso = datetime.now(config.tz).replace(microsecond=0).isoformat()
        wid = db.add_watch(
            user_id=user_id,
            station_id=trip.station_id,
            dep_date=trip.dep_date,
            dep_time=trip.dep_time,
            route_id=trip.route_id,
            destination=trip.destination,
            created_at=now_iso,
            low_seats_threshold=5,
        )
        d_short = date.fromisoformat(trip.dep_date).strftime("%d.%m")
        bus_s = f" · {html.escape(trip.bus_model)}" if trip.bus_model else ""
        free_s = f"\nВільних місць зараз: <b>{trip.last_free_seats}</b>" if trip.last_free_seats is not None else ""
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="❌ Скасувати стеження", callback_data=f"wdel:{wid}")]
            ]
        )
        await target_msg.answer(
            f"🔔 <b>Стеження увімкнено!</b>\n"
            f"<b>{html.escape(trip.station_name)} → {html.escape(trip.destination)}</b> · "
            f"{d_short} о <b>{trip.dep_time}</b> (№{html.escape(trip.route_id)}{bus_s}){free_s}\n\n"
            "Я повідомлю тебе, якщо:\n"
            "• залишиться ≤5 вільних місць,\n"
            "• автобус прибуде на платформу,\n"
            "• рейс скасують або він виїде.",
            reply_markup=kb,
        )

    @router.message(Command("watch"))
    async def cmd_watch(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid) or uid is None:
            return
        _log_request(message)
        raw_args = (command.args or "").strip()
        if not raw_args:
            await message.answer(
                "Приклад: <code>/watch Луцьк 17:00</code> або просто <code>/watch Луцьк</code> (щоб обрати рейс кнопкою).\n"
                "Список активних стежень: /watches"
            )
            return
        analytics = _user_analytics(uid)
        dest_query, dep_time = split_destination_and_time(raw_args)
        destination = await _resolve_or_ask(
            message, analytics, dest_query, action="wpick", extra=dep_time or ""
        )
        if destination is None:
            return
        trips = analytics.find_upcoming_trips_for_watch(destination, dep_time=dep_time)
        if not trips:
            hint = f" о {dep_time}" if dep_time else ""
            await message.answer(
                f"Не знайшов активних найближчих рейсів до <b>{html.escape(destination)}</b>{hint} на табло зараз."
            )
            return
        if len(trips) == 1 and dep_time:
            await _activate_watch_for_trip(message, uid, trips[0])
            return
        await message.answer(
            f"🔔 Обери рейс до <b>{html.escape(destination)}</b>, за яким стежити:",
            reply_markup=_watch_trip_picker_keyboard(trips, analytics.is_multi_station),
        )

    @router.message(Command("watches"))
    async def cmd_watches(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid) or uid is None:
            return
        _log_request(message)
        watches = db.get_user_watches(uid)
        st_names = {s.station_id: s.station_name for s in config.stations}
        kb = _watches_cancel_keyboard(watches) if watches else None
        await _send_chunks(message, format_user_watches(watches, st_names), reply_markup=kb)

    @router.message(Command("prices", "price"))
    async def cmd_prices(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        _log_request(message)
        analytics = _user_analytics(uid)
        query = (command.args or "").strip()
        if not query:
            changes = analytics.get_recent_price_changes(days=30)
            await _send_chunks(
                message, format_recent_price_changes(changes, analytics.station_name, days=30)
            )
            return
        destination = await _resolve_or_ask(message, analytics, query, action="pr")
        if destination is None:
            return
        report = analytics.get_prices_report(destination)
        await _send_chunks(
            message,
            format_prices_report(report),
            reply_markup=_dest_actions_keyboard(
                destination, _today().weekday(), _is_fav(uid, destination)
            ),
        )

    @router.message(Command("digest"))
    async def cmd_digest(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid) or uid is None:
            return
        _log_request(message)
        current = db.get_user_digest(uid)
        favs = db.get_user_favorites(uid)
        await message.answer(
            _digest_settings_text(current, len(favs)),
            reply_markup=_digest_settings_keyboard(current),
        )

    @router.message(F.text & ~F.text.startswith("/"))
    async def handle_plain_text(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not _is_allowed(uid):
            return
        text = (message.text or "").strip()
        if not text:
            return

        # Handle bottom ReplyKeyboard shortcuts
        if text == BTN_FAV:
            await cmd_fav(message)
            return
        if text == BTN_WATCHES:
            await cmd_watches(message)
            return
        if text == BTN_DIGEST:
            await cmd_digest(message)
            return
        if text == BTN_PRICES:
            _log_request(message)
            analytics = _user_analytics(uid)
            changes = analytics.get_recent_price_changes(days=30)
            await _send_chunks(
                message, format_recent_price_changes(changes, analytics.station_name, days=30)
            )
            return
        if text == BTN_TOP:
            _log_request(message)
            analytics = _user_analytics(uid)
            await _send_chunks(message, format_station_top(analytics.get_station_top(days=30)))
            return
        if text == BTN_STATIONS:
            await cmd_station(message)
            return
        if text == BTN_STATUS:
            await cmd_status(message)
            return
        if text == BTN_HELP:
            await cmd_help(message)
            return

        _log_request(message)

        analytics = _user_analytics(uid)
        today = _today()
        dest_query, day_spec = split_destination_and_day(text, today)
        if day_spec is not None:
            await _handle_day_request(message, uid, analytics, text)
            return

        destination = await _resolve_or_ask(message, analytics, dest_query, action="now")
        if destination is None:
            return
        report = analytics.get_live_board(destination)
        await _send_chunks(
            message,
            format_live_board(report),
            reply_markup=_dest_actions_keyboard(destination, today.weekday(), _is_fav(uid, destination)),
        )

    @router.callback_query()
    async def handle_callbacks(callback: CallbackQuery) -> None:
        uid = callback.from_user.id if callback.from_user else None
        if not _is_allowed(uid):
            await callback.answer("Доступ обмежено.", show_alert=True)
            return
        data = callback.data or ""
        parts = data.split(":")
        if len(parts) < 2 or callback.message is None:
            await callback.answer()
            return

        action = parts[0]
        msg = callback.message
        now_iso = datetime.now(config.tz).replace(microsecond=0).isoformat()

        if action == "st_t":
            target_sid = parts[1]
            if target_sid not in stations_by_id or uid is None:
                await callback.answer("Станцію не знайдено.", show_alert=True)
                return
            current_ids = [s.station_id for s in _user_selected_stations(uid)]
            if target_sid in current_ids:
                if len(current_ids) == 1:
                    await callback.answer("Має бути обрана хоча б одна станція!", show_alert=True)
                    return
                new_ids = [sid for sid in current_ids if sid != target_sid]
            else:
                # Preserve configured station order
                chosen = set(current_ids) | {target_sid}
                new_ids = [s.station_id for s in config.stations if s.station_id in chosen]

            db.set_user_stations(uid, new_ids, now_iso)
            selected = _user_selected_stations(uid)
            logger.info("TG user %s stations -> %s", uid, new_ids)
            await callback.answer("Станції оновлено")
            try:
                await msg.edit_text(
                    _station_picker_text(selected),
                    reply_markup=_station_picker_keyboard(config.stations, set(new_ids)),
                )
            except TelegramBadRequest:
                pass
            return

        if action == "st_all":
            if uid is None:
                await callback.answer()
                return
            all_ids = [s.station_id for s in config.stations]
            db.set_user_stations(uid, all_ids, now_iso)
            selected = _user_selected_stations(uid)
            logger.info("TG user %s stations -> ALL", uid)
            await callback.answer("Обрано всі станції")
            try:
                await msg.edit_text(
                    _station_picker_text(selected),
                    reply_markup=_station_picker_keyboard(config.stations, set(all_ids)),
                )
            except TelegramBadRequest:
                pass
            return

        if action == "dg":
            if uid is None:
                await callback.answer()
                return
            sub = parts[1]
            favs = db.get_user_favorites(uid)
            if sub == "now":
                for_tom = len(parts) > 2 and parts[2] == "1"
                await callback.answer()
                analytics = _user_analytics(uid)
                target_d = _today() + timedelta(days=1 if for_tom else 0)
                report = analytics.build_digest(favs, target_date=target_d)
                await _send_chunks(msg, format_digest(report))
                return
            if sub == "set" and len(parts) >= 5:
                h, m, ft = int(parts[2]), int(parts[3]), parts[4] == "1"
                db.set_user_digest(
                    user_id=uid,
                    enabled=True,
                    hour=h,
                    minute=m,
                    for_tomorrow=ft,
                    updated_at=now_iso,
                )
                await callback.answer(f"Розсилку увімкнено о {h:02d}:{m:02d}")
            elif sub == "off":
                db.set_user_digest(
                    user_id=uid,
                    enabled=False,
                    hour=7,
                    minute=30,
                    for_tomorrow=False,
                    updated_at=now_iso,
                )
                await callback.answer("Розсилку вимкнено")
            current = db.get_user_digest(uid)
            try:
                await msg.edit_text(
                    _digest_settings_text(current, len(favs)),
                    reply_markup=_digest_settings_keyboard(current),
                )
            except TelegramBadRequest:
                pass
            return

        if action == "wdel":
            if uid is None or not parts[1].isdigit():
                await callback.answer()
                return
            removed = db.deactivate_watch(int(parts[1]), user_id=uid)
            await callback.answer("Стеження скасовано" if removed else "Уже неактивне")
            watches = db.get_user_watches(uid)
            st_names = {s.station_id: s.station_name for s in config.stations}
            try:
                await msg.edit_text(
                    format_user_watches(watches, st_names),
                    reply_markup=_watches_cancel_keyboard(watches) if watches else None,
                )
            except TelegramBadRequest:
                pass
            return

        if action == "wadd":
            # wadd:<station_id>:<YYYYMMDD>:<HHMM>:<route_id>
            if uid is None or len(parts) < 5:
                await callback.answer()
                return
            st_id, d_comp, tm_comp = parts[1], parts[2], parts[3]
            route_id = ":".join(parts[4:])
            dep_date = f"{d_comp[:4]}-{d_comp[4:6]}-{d_comp[6:8]}"
            dep_time = f"{tm_comp[:2]}:{tm_comp[2:4]}"
            st_cfg = stations_by_id.get(st_id)
            if st_cfg is None:
                await callback.answer("Станцію не знайдено.", show_alert=True)
                return
            # Look up exact trip details from DB
            with db.connection() as conn:
                row = conn.execute(
                    """
                    SELECT destination, bus_model, carrier, price, arr_time, destination_note,
                           COALESCE(max_free_seats, initial_free_seats) AS initial_free_seats,
                           last_free_seats, sold_seats, status_code, status_raw, platform, arrived_platform_time
                    FROM trips
                    WHERE station_id = ? AND dep_date = ? AND dep_time = ? AND route_id = ?
                    """,
                    (st_id, dep_date, dep_time, route_id),
                ).fetchone()
            if row is None:
                await callback.answer("Рейс не знайдено в базі.", show_alert=True)
                return
            trip = LiveTripRow(
                station_id=st_id,
                station_name=st_cfg.station_name,
                dep_date=dep_date,
                dep_time=dep_time,
                arr_time=row["arr_time"],
                route_id=route_id,
                destination=row["destination"],
                destination_note=row["destination_note"],
                bus_model=row["bus_model"],
                carrier=row["carrier"],
                price=row["price"],
                initial_free_seats=row["initial_free_seats"],
                last_free_seats=row["last_free_seats"],
                sold_seats=row["sold_seats"],
                status_code=row["status_code"],
                status_raw=row["status_raw"],
                platform=row["platform"],
                arrived_platform_time=row["arrived_platform_time"],
            )
            await callback.answer("Стеження активовано!")
            await _activate_watch_for_trip(msg, uid, trip)
            return

        dest_h = parts[1]
        analytics = _user_analytics(uid)
        destination = _resolve_hash(analytics, dest_h, fallback_all=all_stations_analytics)
        if destination is None:
            await callback.answer("Пункт не знайдено в базі.", show_alert=True)
            return

        if action == "favcmd":
            if uid is None:
                await callback.answer()
                return
            added = db.toggle_favorite(uid, destination, now_iso)
            favs = db.get_user_favorites(uid)
            await callback.answer("⭐ Додано в улюблені" if added else "Прибрано з улюблених")
            status_line = (
                f"⭐ <b>{html.escape(destination)}</b> додано в улюблені!"
                if added
                else f"🗑 <b>{html.escape(destination)}</b> прибрано з улюблених."
            )
            if favs:
                await msg.answer(
                    f"{status_line}\n\n⭐ <b>Твої улюблені напрямки ({len(favs)}):</b>\nОбери дію в один клік:",
                    reply_markup=_favorites_keyboard(favs),
                )
            else:
                await msg.answer(status_line)
            return

        if action == "fav":
            if uid is None:
                await callback.answer()
                return
            added = db.toggle_favorite(uid, destination, now_iso)
            await callback.answer("⭐ Додано в улюблені (/fav)" if added else "Прибрано з улюблених")
            # Update inline button label in place
            try:
                if msg.reply_markup:
                    new_rows = []
                    for row in msg.reply_markup.inline_keyboard:
                        new_row = []
                        for btn in row:
                            if btn.callback_data == f"fav:{dest_h}":
                                new_row.append(
                                    InlineKeyboardButton(
                                        text=("★ В улюблених" if added else "⭐ В улюблені"),
                                        callback_data=btn.callback_data,
                                    )
                                )
                            else:
                                new_row.append(btn)
                        new_rows.append(new_row)
                    await msg.edit_reply_markup(
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=new_rows)
                    )
            except TelegramBadRequest:
                pass
            return

        await callback.answer()

        if action == "day":
            extra = parts[2] if len(parts) > 2 else ""
            target_date: date | None = None
            weekday: int | None = None
            if extra.startswith("d="):
                try:
                    target_date = date.fromisoformat(extra[2:])
                    weekday = target_date.weekday()
                except ValueError:
                    weekday = _today().weekday()
            elif extra.isdigit():
                weekday = int(extra) % 7
            else:
                target_date = _today()
                weekday = target_date.weekday()

            report = analytics.get_day_forecast(destination, target_date=target_date, weekday=weekday)
            await _send_chunks(
                msg,
                format_day_forecast(report),
                reply_markup=_day_keyboard(
                    destination, is_fav=_is_fav(uid, destination), active_weekday=report.weekday
                ),
            )
        elif action == "now":
            report = analytics.get_live_board(destination)
            await _send_chunks(
                msg,
                format_live_board(report),
                reply_markup=_dest_actions_keyboard(
                    destination, _today().weekday(), _is_fav(uid, destination)
                ),
            )
        elif action == "week":
            report = analytics.get_weekly_matrix(destination)
            await _send_chunks(
                msg,
                format_weekly_matrix(report),
                reply_markup=_day_keyboard(destination, is_fav=_is_fav(uid, destination)),
            )
        elif action == "hist":
            days = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 14
            report = analytics.get_history(destination, days=days)
            await _send_chunks(
                msg,
                format_history(report),
                reply_markup=_dest_actions_keyboard(
                    destination, _today().weekday(), _is_fav(uid, destination)
                ),
            )
        elif action == "bus":
            report = analytics.get_buses_report(destination)
            await _send_chunks(
                msg,
                format_buses_report(report),
                reply_markup=_dest_actions_keyboard(
                    destination, _today().weekday(), _is_fav(uid, destination)
                ),
            )
        elif action == "tr":
            dep_time = ":".join(parts[2:]) if len(parts) > 2 and parts[2] else None
            report = analytics.get_sales_trend(destination, dep_time=dep_time)
            await _send_chunks(
                msg,
                format_sales_trend(report),
                reply_markup=_dest_actions_keyboard(
                    destination, _today().weekday(), _is_fav(uid, destination)
                ),
            )
        elif action == "exp":
            days = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 30
            csv_bytes, row_count = analytics.export_csv(destination, days=days)
            if row_count == 0:
                await msg.answer(f"За останні {days} дн. немає записів для <b>{html.escape(destination)}</b>.")
                return
            fname = f"busstats_{_safe_filename_slug(destination)}_{days}d.csv"
            doc = BufferedInputFile(csv_bytes, filename=fname)
            await msg.answer_document(
                document=doc,
                caption=(
                    f"📄 <b>Експорт: {html.escape(analytics.station_name)} → {html.escape(destination)}</b>\n"
                    f"Період: {days} дн. · рядків: <b>{row_count}</b>"
                ),
            )
        elif action == "best":
            extra = parts[2] if len(parts) > 2 else ""
            target_date = None
            weekday = None
            if extra.startswith("d="):
                try:
                    target_date = date.fromisoformat(extra[2:])
                    weekday = target_date.weekday()
                except ValueError:
                    weekday = _today().weekday()
            elif extra.isdigit():
                weekday = int(extra) % 7
            else:
                target_date = _today()
                weekday = target_date.weekday()
            report = analytics.get_best_trips(destination, target_date=target_date, weekday=weekday)
            await _send_chunks(
                msg,
                format_best_trips(report),
                reply_markup=_day_keyboard(
                    destination, is_fav=_is_fav(uid, destination), active_weekday=report.weekday
                ),
            )
        elif action == "ch":
            await _send_chart_for_destination(msg, uid, analytics, destination)
        elif action == "pr":
            report = analytics.get_prices_report(destination)
            await _send_chunks(
                msg,
                format_prices_report(report),
                reply_markup=_dest_actions_keyboard(
                    destination, _today().weekday(), _is_fav(uid, destination)
                ),
            )
        elif action == "wpick":
            if uid is None:
                return
            dep_time = ":".join(parts[2:]) if len(parts) > 2 and parts[2] else None
            trips = analytics.find_upcoming_trips_for_watch(destination, dep_time=dep_time)
            if not trips:
                await msg.answer(
                    f"На поточному табло немає активних рейсів до <b>{html.escape(destination)}</b> для стеження."
                )
                return
            if len(trips) == 1 and dep_time:
                await _activate_watch_for_trip(msg, uid, trips[0])
                return
            await msg.answer(
                f"🔔 Обери рейс до <b>{html.escape(destination)}</b>, за яким стежити:",
                reply_markup=_watch_trip_picker_keyboard(trips, analytics.is_multi_station),
            )

    dp.include_router(router)
    return bot, dp


async def register_bot_commands(bot: Bot) -> None:
    commands = [
        BotCommand(command="day", description="Прогноз на день (напр. Луцьк пт)"),
        BotCommand(command="best", description="Найкращі рейси (вільні, надійні, автобуси)"),
        BotCommand(command="now", description="Зараз на табло (напр. Луцьк)"),
        BotCommand(command="watch", description="Стежити за рейсом (місця/платформа/скасування)"),
        BotCommand(command="watches", description="Мої активні стеження"),
        BotCommand(command="buses", description="Які автобуси й перевізники їздять"),
        BotCommand(command="prices", description="Ціни по годинах та історія підвищень"),
        BotCommand(command="digest", description="Щоденний дайджест по улюблених маршрутах"),
        BotCommand(command="chart", description="Графік завантаженості картинкою (PNG)"),
        BotCommand(command="top", description="Топ напрямків, пікові години, перевізники"),
        BotCommand(command="history", description="Історія за 14 днів"),
        BotCommand(command="week", description="Таблиця день тижня × час"),
        BotCommand(command="trend", description="За скільки годин розкуповують квитки"),
        BotCommand(command="export", description="Експорт історії в CSV для Excel"),
        BotCommand(command="fav", description="Улюблені маршрути"),
        BotCommand(command="routes", description="Список кінцевих пунктів"),
        BotCommand(command="station", description="Вибір автостанцій (1 або кілька)"),
        BotCommand(command="status", description="Стан збирача і бази"),
        BotCommand(command="backup", description="Завантажити бекап бази (.db.gz)"),
        BotCommand(command="help", description="Довідка по командах"),
    ]
    await bot.set_my_commands(commands)
