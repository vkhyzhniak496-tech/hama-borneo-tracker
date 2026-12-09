from pathlib import Path
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sqlalchemy import create_engine

DEFAULT_DB_PATH = Path("resources/jozefoslaw.db")

WEEKLY_SUMMARY_SQL = """
WITH weekly_readings AS (
    SELECT
        date(timestamp, '-6 days', 'weekday 1') AS week_start,
        date(timestamp, '-6 days', 'weekday 1', '+6 days') AS week_end,
        temperature,
        outdoor_temperature,
        humidity,
        outdoor_humidity
    FROM readings
    WHERE temperature BETWEEN -40 AND 70
      AND humidity BETWEEN 0 AND 100
)
SELECT
    week_start,
    week_end,
    COUNT(*) AS n,
    AVG(temperature) AS temp_in_avg,
    AVG(outdoor_temperature) AS temp_out_avg,
    AVG(humidity) AS hum_in_avg,
    AVG(outdoor_humidity) AS hum_out_avg
FROM weekly_readings
GROUP BY week_start, week_end
ORDER BY week_start ASC
"""


def plot_weekly_averages(
    db_path: Path = DEFAULT_DB_PATH,
    out_file: Path | None = Path("srednie_tygodniowe.png"),
    show_chart: bool = True,
) -> pd.DataFrame:
    engine = create_engine(f"sqlite:///{db_path}")
    df = pd.read_sql(
        WEEKLY_SUMMARY_SQL,
        engine,
        parse_dates=["week_start", "week_end"],
    ).sort_values("week_start", ignore_index=True)

    if df.empty:
        return df

    x = np.arange(len(df))
    labels = [
        f"{r.week_start:%d.%m}–{r.week_end:%d.%m}\n({int(r.n)})"
        for r in df.itertuples()
    ]

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11.5, 6.8), sharex=True)

    ax1.plot(x, df["temp_in_avg"], color="#1f77b4", marker="o", markersize=5, linewidth=1.6, label="Pokój — śr. temp. (°C)")
    out_t = df.dropna(subset=["temp_out_avg"])
    if not out_t.empty:
        ax1.plot(x[out_t.index], out_t["temp_out_avg"], color="#ff7f0e", marker="s", markersize=5, linestyle="--", linewidth=1.5, label="Zewnątrz — śr. temp. (°C)")
    ax1.set_title("Średnie tygodniowe: temperatura i wilgotność (pokój vs zewnątrz)")
    ax1.set_ylabel("Średnia temp. (°C)")
    ax1.legend(loc="lower left")
    ax1.grid(True, alpha=0.35)

    ax2.plot(x, df["hum_in_avg"], color="#2ca02c", marker="o", markersize=5, linewidth=1.6, label="Pokój — śr. wilgotność (%)")
    out_h = df.dropna(subset=["hum_out_avg"])
    if not out_h.empty:
        ax2.plot(x[out_h.index], out_h["hum_out_avg"], color="#9467bd", marker="s", markersize=5, linestyle="--", linewidth=1.5, label="Zewnątrz — śr. wilgotność (%)")
    ax2.set_ylabel("Średnia wilgotność (%)")
    ax2.set_xlabel("Zakres tygodnia (dd.mm–dd.mm), liczba pomiarów")
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, rotation=30, ha="right", fontsize=9)
    ax2.legend(loc="lower left")
    ax2.grid(True, alpha=0.35)

    plt.tight_layout()
    if out_file:
        plt.savefig(out_file, dpi=150)
    if show_chart:
        plt.show()

    return df


if __name__ == "__main__":
    plot_weekly_averages()