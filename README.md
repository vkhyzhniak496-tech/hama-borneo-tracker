# Hama Borneo Tracker

A lightweight self-hosted microclimate logger built with **FastAPI**, **SQLite**, and a minimal **Jinja2** web UI, paired with **Open-Meteo** outdoor weather lookup, **Absolute Humidity (**$AH$**)** calculations, and **SQL + Pandas / Matplotlib** analysis.

## Running the App

Start the server directly:

```
python main.py

```

The server listens on `0.0.0.0:8050`:

* `/` — lightweight web UI for manual or photo-scanned logging and recent history

* `/api/scan` — classic CV endpoint to extract temperature and humidity from a station photo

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

* **Bathroom & human activity:** `access to the ventilation shaft` (in the bathroom) and day-to-day human activity (being in the room, cleaning, laundry, opening doors/windows) strongly shape room temperature regime and moisture shifts, which a single sensor and basic state flags only partially capture.



## Photo-to-Form LCD Scanner (`POST /api/scan`)

The app includes an offline **classic Computer Vision** module (`scanner.py`, OpenCV + NumPy) that reads indoor temperature and relative humidity directly from a photo of the Hama Borneo display and populates the form fields for review before saving.

### Classic CV Pipeline

1. **LCD Rectification:** **CLAHE**, **Canny / Otsu** contours, and **Douglas–Peucker** polygon approximation locate the station bezel / LCD quadrilateral and apply a **homography perspective warp** (`540×500`), projecting the fixed inner LCD region when the outer white bezel is detected.
2. **Illumination-Invariant Ink Extraction:** Combines CIE Lab $L^*$ with $\min(R, G, B)$ and normalizes against a **morphologically closed** local background ($\frac{\text{bg} - \text{lum}}{\text{bg}}$), followed by **local Otsu thresholding** on the upper-right digit quadrant to isolate black LCD segments under shadows and flash glare.
3. **Divider Anchoring & Deskew:** **Probabilistic Hough Line** detection + **$L_2$ least-squares line fitting** locates the mid-screen divider bar to level residual tilt and anchor the humidity/temperature ROIs.
4. **7-Segment Recognition:** **Affine de-shearing** straightens the slanted LCD glyphs, **vertical projection profiles** segment individual digits without splitting gapped segments, and **soft $L_1$ zone template matching** classifies `0`–`9` (including hooked `7` and narrow `.1`) with a confidence score.

For reliable detection, shoot with **flash enabled** (`1×` lens, station roughly centered)—even non-horizontal handheld photos from ~50 cm away are good enough to capture the readings accurately. Pass `?debug=true` (or enable **Podgląd CV** in the UI) to inspect the warped LCD and detected digit boxes.

### Iterative Agent Workflow & Real-Photo Calibration

The CV module was built and tuned in an iterative human-in-the-loop agent workflow, where **real-life photos of the physical weather station** played the decisive role in defining optimal capture conditions and simplifying the pipeline:

* **Initial prototype vs. real lighting:** An early, general-purpose version (~1,240 lines) relied on many defensive fallbacks and synthetic perturbations. Testing on actual phone photos revealed that **flash photography** significantly improved LCD digit contrast.
* **Framing rules & hardware geometry:** Iterating with real 9:16 viewfinder captures (`1×` lens, station centered in the middle third of a 3×3 grid) showed that the inner LCD covers only ~3.9–11% of the frame and its top-left border can be clipped by flash glare, while the outer white bezel remains crisp. Using the physical bezel-to-LCD ratio (`[0.215..0.785]`) and lowering the contour area threshold to `2.5%` recovered full-resolution inner-LCD reads (~80%+ confidence).
* **Simplification driven by controlled lighting:** Controlling the physics of light at capture time (using flash and consistent framing in the room) is what made the CV pipeline simple and maintainable. Because clean, high-contrast real photos consistently resolved through a single primary path (Canny/Otsu bezel-or-LCD quad → illumination-invariant black-ink local Otsu → fixed-proportion 7-segment ROIs), redundant fallback branches could be pruned—cutting `scanner.py` by more than half and making scans 2–4× faster, while still reading non-horizontal handheld photos from ~50 cm away reliably.

## Project Layout

```
hama-borneo-tracker/
├── resources/          # Local SQLite database (gitignored)
├── static/             # Stylesheet
├── templates/          # Jinja2 web UI template
├── analysis.py         # Average weekly temperature/humidity visualisation
├── database.py         # SQLite engine, session, and Reading model
├── main.py             # FastAPI app, form/table view, and REST endpoints
├── scanner.py          # Classic OpenCV 7-segment LCD reader (POST /api/scan)
├── schemas.py          # Pydantic validation schemas
└── weather.py          # Open-Meteo client, weather icons, and AH calculation

```