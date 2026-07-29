from datetime import datetime
from typing import Optional
from pydantic import BaseModel


class ReadingOut(BaseModel):
    id: int
    session_id: int
    timestamp: datetime
    elapsed_seconds: float
    throttle_percent: float
    voltage: float
    current: float
    power: float
    thrust: float
    efficiency: float
    rpm: Optional[float] = None
    temperature: Optional[float] = None
    esc_temperature: Optional[float] = None
    battery_temperature: Optional[float] = None
    propeller_direction: Optional[str] = None

    class Config:
        from_attributes = True


class SessionOut(BaseModel):
    id: int
    name: Optional[str]
    motor: Optional[str]
    esc: Optional[str]
    battery: Optional[str]
    started_at: datetime
    ended_at: Optional[datetime]
    is_running: bool

    class Config:
        from_attributes = True


class StartTestRequest(BaseModel):
    name: Optional[str] = None


class ThrottleStepRequest(BaseModel):
    direction: str  # "up" or "down" — one 5% step, mirroring a single keypress


class CalibrationRequest(BaseModel):
    voltage_factor: Optional[float] = None
    current_factor: Optional[float] = None
    thrust_factor: Optional[float] = None


class CalibrationOut(BaseModel):
    voltage_factor: float
    current_factor: float
    thrust_factor: float


class StatusOut(BaseModel):
    running: bool
    armed: bool = False
    commanded_throttle: int = 0
    hardware_connected: bool = False
    last_open_error: Optional[str] = None
    calibration: Optional[CalibrationOut] = None
    session: Optional[SessionOut] = None
    latest: Optional[ReadingOut] = None
