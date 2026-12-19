from __future__ import annotations

import io
from datetime import date

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np

from busstats.analytics import LiveBoardReport, WeeklyMatrixReport
from busstats.formatting import WEEKDAY_SHORT


def _render_weekly_heatmap(matrix: WeeklyMatrixReport) -> bytes:
    times = matrix.times
    n_rows = len(times)
    data = np.full((n_rows, 7), np.nan, dtype=float)
    has_run = np.zeros((n_rows, 7), dtype=bool)

    for r_idx, t in enumerate(times):
        for wd in range(7):
            cell = matrix.grid[t][wd]
            if cell.total_runs > 0:
                has_run[r_idx, wd] = True
            if cell.avg_sold is not None:
                data[r_idx, wd] = cell.avg_sold

    fig_h = max(4.8, min(14.5, 2.2 + n_rows * 0.34))
    fig, ax = plt.subplots(figsize=(7.6, fig_h), dpi=150)
    fig.patch.set_facecolor("#ffffff")
    ax.set_facecolor("#f1f5f9")

    vmax = float(np.nanmax(data)) if np.any(~np.isnan(data)) else 1.0
    vmax = max(vmax, 1.0)

    cmap = plt.get_cmap("YlOrRd").with_extremes(bad="#f1f5f9")

    im = ax.imshow(data, cmap=cmap, aspect="auto", vmin=0.0, vmax=vmax)

    ax.set_xticks(range(7))
    ax.set_xticklabels(WEEKDAY_SHORT, fontsize=10, fontweight="bold", color="#0f172a")
    ax.xaxis.tick_top()

    ax.set_yticks(range(n_rows))
    ax.set_yticklabels(times, fontsize=9, color="#0f172a")

    # Subtle white gridlines between cells
    ax.set_xticks(np.arange(-0.5, 7, 1), minor=True)
    ax.set_yticks(np.arange(-0.5, n_rows, 1), minor=True)
    ax.grid(which="minor", color="#ffffff", linestyle="-", linewidth=1.2)
    ax.tick_params(which="minor", bottom=False, left=False, top=False)

    for r_idx in range(n_rows):
        for wd in range(7):
            val = data[r_idx, wd]
            if not np.isnan(val):
                text_color = "#ffffff" if val >= vmax * 0.62 else "#0f172a"
                ax.text(
                    wd,
                    r_idx,
                    f"{val:.0f}",
                    ha="center",
                    va="center",
                    fontsize=8.5,
                    fontweight="bold",
                    color=text_color,
                )
            elif has_run[r_idx, wd]:
                ax.text(wd, r_idx, "·", ha="center", va="center", fontsize=10, color="#94a3b8")

    cbar = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.03)
    cbar.set_label("Середня к-сть куплених місць", fontsize=9, color="#334155")
    cbar.ax.tick_params(labelsize=8)

    ax.set_title(
        f"{matrix.station_name} → {matrix.destination}\n"
        f"Теплова карта попиту (день тижня × час, за {matrix.lookback_days} дн.)",
        fontsize=11,
        fontweight="bold",
        color="#0f172a",
        pad=26,
    )

    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    return buf.getvalue()


def _render_live_bars(live: LiveBoardReport) -> bytes | None:
    active = [
        t
        for t in live.trips
        if t.status_code in ("on_sale", "at_platform") and t.last_free_seats is not None
    ]
    if not active:
        return None

    # Keep at most 28 upcoming trips so chart stays crisp on mobile
    active = active[:28]

    labels: list[str] = []
    sold_vals: list[int] = []
    free_vals: list[int] = []

    for t in active:
        d_short = date.fromisoformat(t.dep_date).strftime("%d.%m")
        st_tag = f"[{t.station_name}] " if live.is_multi_station else ""
        bus_tag = f" {t.bus_model[:10]}" if t.bus_model else ""
        labels.append(f"{st_tag}{d_short} {t.dep_time}{bus_tag}")
        sold_vals.append(int(t.sold_seats or 0))
        free_vals.append(int(t.last_free_seats or 0))

    y = np.arange(len(labels))
    fig_h = max(4.2, min(13.0, 2.0 + len(labels) * 0.34))
    fig, ax = plt.subplots(figsize=(8.0, fig_h), dpi=150)
    fig.patch.set_facecolor("#ffffff")
    ax.set_facecolor("#f8fafc")

    ax.barh(y, sold_vals, color="#f97316", label="Куплено місць", height=0.68)
    ax.barh(y, free_vals, left=sold_vals, color="#cbd5e1", label="Вільно місць", height=0.68)

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=8.5, color="#0f172a")
    ax.invert_yaxis()
    ax.set_xlabel("Кількість місць", fontsize=9, color="#334155")
    ax.grid(axis="x", linestyle="--", alpha=0.45, color="#94a3b8")
    ax.set_axisbelow(True)

    max_total = max((s + f for s, f in zip(sold_vals, free_vals)), default=10)
    ax.set_xlim(0, max_total * 1.18 + 2)

    for idx, (s, f) in enumerate(zip(sold_vals, free_vals)):
        ax.text(
            s + f + 0.5,
            idx,
            f"купили {s} / віл. {f}",
            va="center",
            ha="left",
            fontsize=8,
            color="#334155",
        )

    ts_part = f"станом на {live.board_timestamp}" if live.board_timestamp else "поточне табло"
    ax.set_title(
        f"{live.station_name} → {live.destination}\n"
        f"Заповненість найближчих рейсів ({ts_part})",
        fontsize=11,
        fontweight="bold",
        color="#0f172a",
        pad=14,
    )
    ax.legend(loc="lower right", frameon=True, facecolor="#ffffff", fontsize=8.5)

    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    return buf.getvalue()


def render_destination_chart(
    matrix: WeeklyMatrixReport,
    live: LiveBoardReport,
) -> tuple[bytes, str] | None:
    """Renders PNG chart for destination.

    Uses weekly heatmap when historical sales data exists across >= 2 slots,
    otherwise renders a live upcoming-trips bar chart.
    Returns (png_bytes, mode) where mode is 'heatmap' or 'live'.
    """
    filled_cells = sum(
        1
        for t in matrix.times
        for wd in range(7)
        if matrix.grid[t][wd].avg_sold is not None
    )
    if filled_cells >= 2:
        return _render_weekly_heatmap(matrix), "heatmap"

    live_png = _render_live_bars(live)
    if live_png is not None:
        return live_png, "live"

    if filled_cells >= 1:
        return _render_weekly_heatmap(matrix), "heatmap"
    return None
