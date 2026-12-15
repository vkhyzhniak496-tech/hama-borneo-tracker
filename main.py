from datetime import datetime
from typing import List, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from PIL import UnidentifiedImageError
from sqlalchemy.orm import Session
from fastapi.staticfiles import StaticFiles


from database import Reading, get_db
from scanner import scan_station_image
import schemas
from weather import (
    calculate_absolute_humidity,
    get_current_outdoor_weather,
    get_weather_icon,
)

app = FastAPI(title="Hama Borneo Logger API", version="1.2.28")
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")
WINDOW_ICONS = {
    "closed": "🪟⏹",
    "micro": "🪟≈",
    "tilt": "🪟◺",
    "open": "🪟◽",
}


def _record_reading(
    db: Session,
    temperature: float,
    humidity: float,
    timestamp: Optional[datetime],
    window_state: str,
    door_open: bool,
    condensation: bool,
) -> Reading:
    """Wspólna funkcja pomocnicza: pobiera pogodę i zapisuje odczyt w bazie."""
    ts = timestamp or datetime.now()
    out_temp, out_hum, wcode = get_current_outdoor_weather()

    entry = Reading(
        temperature=temperature,
        humidity=humidity,
        outdoor_temperature=out_temp,
        outdoor_humidity=out_hum,
        weather_code=wcode,
        timestamp=ts,
        window_state=window_state,
        door_open=door_open,
        condensation=condensation,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


# ==========================================
# 1. WIDOKI HTML
# ==========================================


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request, db: Session = Depends(get_db)):
    readings = (
        db.query(Reading).order_by(Reading.timestamp.desc()).limit(50).all()
    )

    readings_view = []
    for r in readings:
        indoor_ah = calculate_absolute_humidity(r.temperature, r.humidity)
        outdoor_ah = calculate_absolute_humidity(
            r.outdoor_temperature, r.outdoor_humidity
        )

        vent_status = None
        if indoor_ah is not None and outdoor_ah is not None:
            vent_status = "drying" if outdoor_ah < indoor_ah else "humidifying"

        readings_view.append(
            {
                "id": r.id,
                "timestamp": r.timestamp,
                "temperature": r.temperature,
                "humidity": r.humidity,
                "indoor_ah": indoor_ah,
                "outdoor_temperature": r.outdoor_temperature,
                "outdoor_humidity": r.outdoor_humidity,
                "outdoor_ah": outdoor_ah,
                "vent_status": vent_status,
                "icon": get_weather_icon(r.weather_code),
                "delta_temp": (
                    round(r.temperature - r.outdoor_temperature, 1)
                    if r.outdoor_temperature is not None
                    else None
                ),
                "window_state": r.window_state or "micro",
                "window_icon": WINDOW_ICONS.get(r.window_state, "🪟≈"),
                "door_open": bool(r.door_open),
                "condensation": bool(r.condensation),
            }
        )

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "readings": readings_view,
            "now": datetime.now().strftime("%Y-%m-%dT%H:%M"),
        },
    )


@app.post("/add", include_in_schema=False)
def form_add_reading(
    temperature: float = Form(...),
    humidity: float = Form(...),
    reading_time: Optional[str] = Form(None),
    window_state: str = Form("micro"),
    door_open: Optional[str] = Form(None),
    condensation: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    ts = datetime.fromisoformat(reading_time) if reading_time else None
    _record_reading(
        db=db,
        temperature=temperature,
        humidity=humidity,
        timestamp=ts,
        window_state=window_state,
        door_open=(door_open in ("on", "true", "1")),
        condensation=(condensation in ("on", "true", "1")),
    )
    return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/delete/{reading_id}", include_in_schema=False)
def delete_reading_form(reading_id: int, db: Session = Depends(get_db)):
    reading = db.query(Reading).filter(Reading.id == reading_id).first()
    if reading:
        db.delete(reading)
        db.commit()
    return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)


# ==========================================
# 2.REST API
# ==========================================


@app.post(
    "/api/readings",
    response_model=schemas.ReadingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Dodaj nowy odczyt (JSON)",
)
def create_reading(
    payload: schemas.ReadingCreate, db: Session = Depends(get_db)
):
    return _record_reading(
        db=db,
        temperature=payload.temperature,
        humidity=payload.humidity,
        timestamp=payload.timestamp,
        window_state=payload.window_state,
        door_open=payload.door_open,
        condensation=payload.condensation,
    )


@app.get(
    "/api/readings",
    response_model=List[schemas.ReadingResponse],
    summary="Pobierz listę odczytów",
)
def get_readings(
    limit: int = 50, offset: int = 0, db: Session = Depends(get_db)
):
    return (
        db.query(Reading)
        .order_by(Reading.timestamp.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )


MAX_SCAN_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB


@app.post(
    "/api/scan",
    response_model=schemas.ScanResponse,
    summary="Odczytaj temperaturę i wilgotność ze zdjęcia stacji Hama Borneo (CV)",
)
def scan_station_photo(
    file: UploadFile = File(..., description="Zdjęcie ekranu stacji Hama Borneo"),
    debug: bool = False,
):
    image_bytes = file.file.read(MAX_SCAN_IMAGE_BYTES + 1)
    if not image_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Przesłany plik jest pusty.",
        )
    if len(image_bytes) > MAX_SCAN_IMAGE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Plik obrazu jest zbyt duży (maks. 15 MB).",
        )

    try:
        result = scan_station_image(image_bytes, debug=debug)
    except UnidentifiedImageError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nieprawidłowy format obrazu. Prześlij zdjęcie JPG, PNG lub WebP.",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Nie udało się przeanalizować zdjęcia: {exc}",
        )

    return schemas.ScanResponse(
        temperature=result.temperature,
        humidity=result.humidity,
        confidence=result.confidence,
        warnings=result.warnings,
        details=result.details,
        debug_image_b64=result.debug_image_b64,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8050, reload=False)