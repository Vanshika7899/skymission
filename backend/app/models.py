from sqlalchemy import Column, Integer, Float, String, DateTime, ForeignKey, Boolean
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class TestSession(Base):
    """One full motor test run, from START TEST to STOP TEST."""
    __tablename__ = "test_sessions"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(120), nullable=True)
    motor = Column(String(120), default="A2212/6T 2200KV")
    esc = Column(String(120), default="30A")
    battery = Column(String(120), default="13.2V Li-Ion")
    started_at = Column(DateTime(timezone=True), server_default=func.now())
    ended_at = Column(DateTime(timezone=True), nullable=True)
    is_running = Column(Boolean, default=True)

    readings = relationship(
        "Reading", back_populates="session", cascade="all, delete-orphan"
    )


class Reading(Base):
    """A single telemetry sample captured from the ESP32 over serial."""
    __tablename__ = "readings"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("test_sessions.id"), index=True)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    elapsed_seconds = Column(Float)  # seconds since test start, convenient for x-axis

    throttle_percent = Column(Float)
    voltage = Column(Float)
    current = Column(Float)
    power = Column(Float)
    thrust = Column(Float)          # grams
    efficiency = Column(Float)      # g/W = thrust / power

    rpm = Column(Float, nullable=True)
    temperature = Column(Float, nullable=True)          # motor temp, °C
    esc_temperature = Column(Float, nullable=True)       # °C
    battery_temperature = Column(Float, nullable=True)   # °C
    propeller_direction = Column(String(20), nullable=True)

    session = relationship("TestSession", back_populates="readings")
