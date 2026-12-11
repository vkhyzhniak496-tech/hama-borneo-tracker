from pathlib import Path
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from matplotlib.ticker import MultipleLocator
import numpy as np
import pandas as pd
from sqlalchemy import create_engine

DB_PATH = Path("resources/design_sinking.db")
engine = create_engine(f"sqlite:///{DB_PATH}")

STATE_COLORS = {
    "closed": "#dc2626",  # czerwony — zamknięte
    "micro": "#2563eb",   # niebieski — mikrowentylacja
    "tilt": "#d97706",    # pomarańczowy — uchył
    "open": "#059669",    # zielony — na oścież
}

STATE_LABELS = {
    "closed": "Zamknięte (closed)",
    "micro": "Mikrowentylacja (micro)",
    "tilt": "Uchył (tilt)",
    "open": "Na oścież (open)",
}


def plot_december_by_window_state(
    show_chart: bool = True,
    out_file: str | None = None,
) -> pd.DataFrame:
    df = pd.read_sql(
        """
        SELECT
            timestamp,
            temperature,
            outdoor_temperature,
            window_state,
            door_open
        FROM readings
        WHERE timestamp >= '2026-12-11 00:00:00'
          AND timestamp <  '2027-01-01 00:00:00'
          AND temperature BETWEEN -40 AND 70
        """,
        engine,
        parse_dates=["timestamp"],
    )

    if df.empty:
        print("Brak pomiarów w grudniu.")
        return df

    df["window_state"] = df["window_state"].fillna("micro")

    fig, ax = plt.subplots(figsize=(11.5, 6))

    x_num = df["timestamp"].map(lambda t: t.timestamp()).to_numpy()
    y_in = df["temperature"].to_numpy(dtype=float)

    # Ciągła linia łącząca wszystkie punkty w kolejności chronologicznej
    ax.plot(
        df["timestamp"],
        y_in,
        color="#94a3b8",
        linestyle="-",
        linewidth=1.1,
        alpha=0.75,
        zorder=2,
        label="Przebieg pomiarów",
    )

    # Odcinki kolorowane stanem okna
    if len(df) >= 2:
        points = np.column_stack([x_num, y_in]).reshape(-1, 1, 2)
        segments = np.concatenate([points[:-1], points[1:]], axis=1)
        seg_colors = [
            STATE_COLORS.get(state, "#64748b") for state in df["window_state"].iloc[:-1]
        ]
        lc = LineCollection(segments, colors=seg_colors, linewidths=2.0, zorder=3)
        ax.add_collection(lc)

    # Markery dla każdego pomiaru
    for state, group in df.groupby("window_state"):
        ax.scatter(
            group["timestamp"],
            group["temperature"],
            color=STATE_COLORS.get(state, "#64748b"),
            s=28,
            zorder=4,
        )

    # Otwarte drzwi — obwódka wokół punktu
    if "door_open" in df.columns:
        doors = df[df["door_open"].fillna(False).astype(bool)]
        if not doors.empty:
            ax.scatter(
                doors["timestamp"],
                doors["temperature"],
                facecolors="none",
                edgecolors="#111827",
                s=72,
                linewidths=1.4,
                zorder=5,
            )

    # Temperatura zewnętrzna jako linia odniesienia
    outdoor = df.dropna(subset=["outdoor_temperature"])
    if not outdoor.empty:
        ax.plot(
            outdoor["timestamp"],
            outdoor["outdoor_temperature"],
            color="#64748b",
            linestyle="--",
            linewidth=1.3,
            marker="x",
            markersize=3.5,
            alpha=0.85,
            zorder=2,
        )

    # Odstęp podziałki w pionie co 2.5°C
    ax.yaxis.set_major_locator(MultipleLocator(2.5))

    legend_handles = [
        Line2D([0], [0], color="#94a3b8", linewidth=1.2, label="Przebieg pomiarów"),
    ] + [
        Line2D(
            [0], [0],
            color=STATE_COLORS[st],
            marker="o",
            markersize=6,
            linewidth=2,
            label=STATE_LABELS[st],
        )
        for st in STATE_COLORS
        if st in set(df["window_state"])
    ]
    if not outdoor.empty:
        legend_handles.append(
            Line2D(
                [0], [0],
                color="#64748b",
                linestyle="--",
                marker="x",
                markersize=5,
                linewidth=1.3,
                label="Zewnątrz (°C)",
            )
        )
    if "door_open" in df.columns and df["door_open"].fillna(False).astype(bool).any():
        legend_handles.append(
            Line2D(
                [0], [0],
                color="none",
                marker="o",
                markerfacecolor="none",
                markeredgecolor="#111827",
                markersize=8,
                markeredgewidth=1.4,
                label="Drzwi otwarte",
            )
        )

    ax.set_xlim(df["timestamp"].min(), df["timestamp"].max())
    y_min = min(
        float(y_in.min()),
        float(outdoor["outdoor_temperature"].min()) if not outdoor.empty else float(y_in.min()),
    )
    y_max = max(
        float(y_in.max()),
        float(outdoor["outdoor_temperature"].max()) if not outdoor.empty else float(y_in.max()),
    )
    ax.set_ylim(np.floor(y_min / 2.5) * 2.5 - 2.5, np.ceil(y_max / 2.5) * 2.5 + 2.5)

    ax.set_title(f"Piątek 12.11 — temperatura w czasie wg stanu okna (n={len(df)})")
    ax.set_xlabel("Czas")
    ax.set_ylabel("Temperatura (°C)")
    ax.legend(handles=legend_handles, loc="best")
    ax.grid(True, alpha=0.3)

    fig.autofmt_xdate()
    plt.tight_layout()

    if out_file:
        plt.savefig(out_file, dpi=150)
        print(f"Zapisano wykres do: {Path(out_file).resolve()}")

    if show_chart:
        plt.show()

    return df


if __name__ == "__main__":
    plot_december_by_window_state(show_chart=True, out_file="dzis_stany.png")