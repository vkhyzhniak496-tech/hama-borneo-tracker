# Hama Borneo Tracker

A lightweight self-hosted microclimate logger built with **FastAPI**, **SQLite**, and a minimal **Jinja2** web UI, paired with **Open-Meteo** outdoor weather lookup, **Absolute Humidity (**$AH$**)** calculations, and **SQL + Pandas / Matplotlib** analysis.

## Running the App

Start the server directly:

```
python main.py

```

The server listens on `0.0.0.0:8050`:

* `/` — lightweight web UI for quick manual logging and recent history

* `/docs` — interactive API documentation

Local database files stored under `resources/` are listed in `.gitignore` and remain local.

## Purpose of the App, Open-Meteo & $AH$ Badge

Relative humidity ($RH$) changes with temperature alone, so it does not indicate how much water vapor is actually present in the air. In practice, the main decision metric here is **Absolute Humidity (**$AH$**, in** $\text{g/m}^3$**)**.

When a reading is recorded, the app queries **Open-Meteo** for outdoor temperature and relative humidity (Warsaw coordinates: `52.1806°N, 21.0483°E`), computes indoor and outdoor $AH$, and displays a simple status badge (`Osusza` / drying or`Nawilża` / humidifying) depending on whether outdoor $AH$ is lower or higher than indoor $AH$.

This quick visual badge and lightweight logging loop are the core purpose of the frontend and API endpoints—providing an immediate, practical sanity check at the moment of recording rather than acting as a heavy continuous telemetry platform.

### Absolute Humidity ($AH$) Formula

1. **Saturation vapor pressure (**$p_{\text{sat}}$**, hPa) at temperature** $T$ **(°C):**

$$
p_{\text{sat}}(T) = 6.1078 \times 10^{\left(\frac{7.5 \times T}{237.3 + T}\right)}
$$

2. **Actual vapor pressure (**$p_{\text{act}}$**, hPa) at relative humidity** $RH$ **(%):**

$$
p_{\text{act}} = p_{\text{sat}}(T) \times \frac{RH}{100}
$$

3. **Absolute humidity (**$AH$**,** $\text{g/m}^3$**):**

$$
AH = \frac{p_{\text{act}} \times 100}{461.5 \times (T + 273.15)} \times 1000
$$

* **Drying (`Osusza`):** $AH_{\text{outdoor}} < AH_{\text{indoor}}$

* **Humidifying (`Nawilża`):** $AH_{\text{outdoor}} \ge AH_{\text{indoor}}$

## Data Analysis, Charting & Model Limitations

Exploratory analysis on the collected SQLite dataset using **SQL** aggregations and **Pandas / Matplotlib** clarified both what the data can reliably show and where the current empirical model reaches its limits.

Inspecting raw time series and short windows highlighted several constraints:

* **Irregular sampling & event clusters:** entries are logged manually at uneven intervals, often clustered around specific events (such as airing out or laundry), which distorts short-window comparisons and prevents reliable moisture-exchange gradient calculations.

* **Short-lived spikes & time-of-day bias:** single readings capture brief fluctuations (such as local humidity peaks while laundry is drying) and reflect when entries happen to be logged rather than continuous room behavior—though weekly averages stay reasonably accurate assuming regular logging without spamming extra entries during short-term episodes.

* **Limits of the current state model:** with sporadic manual logging, window-state tags (`closed`, `micro`, `tilt`, `open`) work as local context, while the dataset as a whole is best suited for tracking broader thermal-humidity regimes — particularly weekly temperature and humidity trends—rather than proving state-to-state dynamics.

* **Bathroom stack & human activity:** access to the real ventilation shaft (in the bathroom) and day-to-day human activity (being in the room, cleaning, laundry, opening doors/windows) strongly shape room temperature and moisture shifts, which a single sensor and basic state flags only partially capture.

Accordingly, **weekly averages** (grouped and ordered by week in SQL and plotted with Pandas/Matplotlib) serve as the primary summary chart, smoothing out isolated episodes into a steady week-by-week view.

## Project Layout

```
hama-borneo-tracker/
├── resources/          # Local SQLite database (gitignored)
├── static/             # Stylesheet
├── templates/          # Jinja2 web UI template
├── analysis.py         # Average weekly temperature/humidity visualisation
├── database.py         # SQLite engine, session, and Reading model
├── main.py             # FastAPI app, form/table view, and REST endpoints
├── schemas.py          # Pydantic validation schemas
└── weather.py          # Open-Meteo client, weather icons, and AH calculation

```