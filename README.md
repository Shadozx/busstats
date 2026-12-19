# BusStats — Bus Station Board Monitor & Telegram Forecast Bot

A polite background collector and Telegram bot (Ukrainian UI) that monitors live departure boards on `bus.com.ua`, stores trip history in SQLite, and forecasts ticket sales, cancellations, delays, bus models, and fare changes.

## Features

- **Daily Forecast (`/day Луцьк пт` or simply `Луцьк пт`)** — for each departure time shows average/min–max tickets sold, seat fill %, bus model, cancellation rate, average delay, and live free seats.
  - Supports natural date tokens: `сьогодні` (today), `завтра` (tomorrow), `25.12`, or weekday (`пн`–`нд`).
- **Live Board + Sellout Risk (`/now Луцьк` or simply `Луцьк`)** — upcoming trips on the board right now with bus model, fare, free seats, tickets purchased since first seen, status, and historical sellout risk indicator (`🟢`/`🟡`/`🔴`).
- **Best Trip Finder (`/best Луцьк пт`)** — ranks the least crowded, most reliable, and most comfortable buses (`МЕРСЕДЕС`, `ІВЕКО`, `ISUZU`, `MAN`, etc.).
- **Live Trip Watch (`/watch Луцьк 17:00`, `/watches`)** — Telegram alerts when ≤5 seats remain, the bus arrives at the platform, is cancelled, or departs.
- **Fare & Gradual Price-Hike Tracking (`/prices Луцьк` / `/prices`)** — hourly tariff breakdown highlighting cheapest (`🟢`) and most expensive (`🔴`) departures, change history, and automatic Telegram alerts for favorited routes whenever a carrier raises or lowers fares by ≥2 UAH.
- **Daily Favorites Digest (`/digest`)** — on-demand or scheduled daily summary (`07:30` today / `21:00` tomorrow) covering cancellations, comfortable buses, peak hours, and recent fare changes.
- **Visual Charts (`/chart Луцьк`)** — PNG weekday × departure-time demand heatmap (or live occupancy bar chart while history is still accumulating).
- **Station Analytics (`/top`)** — busiest destinations, peak departure hours, and carrier reliability rankings.
- **Bus Models & Carriers (`/buses Луцьк`)** — breakdown of bus models and carriers by departure hour.
- **History & Weekly Matrix (`/history Луцьк 14`, `/week Луцьк`)** — recent trip outcomes and a compact weekday × hour sales table.
- **Booking Pace & CSV Export (`/trend Луцьк`, `/export Луцьк 30`)** — how many hours before departure tickets sell out, plus Excel-ready UTF-8-BOM CSV export with estimated revenue.
- **Persistent Bottom Menu, Favorites & Multi-Station Picker (`/fav`, `/routes`, `/station`)** — quick-access ReplyKeyboard menu, partial destination search, and simultaneous monitoring of multiple stations.
- **Polite Collector, Alerts & Backups (`/status`, `/backup`)** — respects `robots.txt` crawl delay (`≥45s`), syncs with server-side board refresh cadence, pauses/slows down during configurable quiet night hours, sends failure alerts (`403` / 3+ errors), writes daily rotating logs, and delivers daily gzipped SQLite backups to Telegram.

## Quick Start (Local)

1. Create a bot via [@BotFather](https://t.me/BotFather) and copy the token.
2. Create `.env` from `.env.example`:
   ```powershell
   Copy-Item .env.example .env
   ```
   Fill in `BOT_TOKEN` (and optionally `STATIONS`, `ADMIN_CHAT_ID`, `ALLOWED_USER_IDS`).
3. Install dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
4. Run the bot together with the background collector:
   ```powershell
   python -m busstats
   ```

### Useful CLI Commands (without Telegram)

```powershell
python -m busstats collect-once     # single board fetch (d=0 and d=-1)
python -m busstats status           # collector and database status
python -m busstats routes рава      # search destinations
python -m busstats now Луцьк       # live board + sellout risk
python -m busstats prices Броди     # hourly fares and price changes
python -m busstats day Луцьк пт    # Friday forecast
python -m busstats history Луцьк   # 14-day trip history
python -m busstats week Луцьк      # weekday x hour matrix
```

## 24/7 Deployment with Docker Compose (VPS)

1. Install Docker and Docker Compose on your Linux VPS, clone the repository, and create `.env`.
2. Start in the background:
   ```bash
   docker compose up -d --build
   ```
3. Follow live logs:
   ```bash
   docker compose logs -f --tail=40
   ```

SQLite data (`./data/busstats.db`) and daily logs (`./data/logs/`) are mounted as a host volume so data persists across container rebuilds. Docker container stdout logs are capped (`10m × 3 files`) in `docker-compose.yml`.

## Tests

```bash
pytest -v
```
