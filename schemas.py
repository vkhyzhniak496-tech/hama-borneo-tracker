from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

WindowState = Literal["closed", "micro", "tilt", "open"]

class ReadingCreate(BaseModel):
    temperature: float = Field(
        ...,
        ge=-40.0,
        le=70.0,
        description="Temperatura wewnątrz (°C)",
        examples=[22.4],
    )
    humidity: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="Wilgotność wewnątrz (%)",
        examples=[48.0],
    )
    timestamp: Optional[datetime] = Field(
        default=None, description="Data i czas odczytu (opcjonalny)"
    )
    window_state: WindowState = Field(default="micro", description="Stan okna: closed, micro, tilt, open")
    door_open: bool = Field(default=False, description="Czy drzwi do pokoju są otwarte?")
    condensation: bool = Field(default=False, description="Czy występuje kondensacja na szybie?")


class ReadingResponse(ReadingCreate):
    id: int
    outdoor_temperature: Optional[float] = None
    outdoor_humidity: Optional[float] = None
    weather_code: Optional[int] = None
    timestamp: datetime

    class Config:
        from_attributes = True


class ScanResponse(BaseModel):
    temperature: Optional[float] = Field(
        default=None, description="Wykryta temperatura wewnątrz (°C)"
    )
    humidity: Optional[int] = Field(
        default=None, description="Wykryta wilgotność wewnątrz (%)"
    )
    confidence: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Pewność odczytu CV (0-1)"
    )
    warnings: List[str] = Field(
        default_factory=list, description="Ostrzeżenia i uwagi diagnostyczne"
    )
    details: Dict[str, Any] = Field(
        default_factory=dict, description="Szczegóły analizy 7-segmentowej"
    )
    debug_image_b64: Optional[str] = Field(
        default=None, description="Obraz diagnostyczny PNG w base64 (gdy debug=true)"
    )