import asyncio
import csv
import io
from datetime import datetime, timezone

from fastapi import FastAPI, Depends, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db, init_db, SessionLocal
from app import models, schemas
from app.serial_reader import reader
from app.websocket_manager import manager

app = FastAPI(title="SkyMission Motor Test Bench API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# in-memory pointers to whatever session is currently active
_state = {"session_id": None, "queue": None, "consumer_task": None}


@app.on_event("startup")
def on_startup():
    init_db()


# ----------------------------------------------------------------------
# Background consumer: drains samples from the serial reader's queue,
# persists them to PostgreSQL, and broadcasts them to any connected UI.
# ----------------------------------------------------------------------
async def _consume_queue(queue: asyncio.Queue, session_id: int):
    db: Session = SessionLocal()
    try:
        while True:
            sample = await queue.get()
            if sample is None:  # sentinel used to stop the consumer
                break
            reading = models.Reading(session_id=session_id, **sample)
            db.add(reading)
            db.commit()
            db.refresh(reading)
            await manager.broadcast({
                "type": "reading",
                "data": schemas.ReadingOut.model_validate(reading).model_dump(mode="json"),
            })
    finally:
        db.close()


@app.post("/api/test/start", response_model=schemas.SessionOut)
async def start_test(payload: schemas.StartTestRequest, db: Session = Depends(get_db)):
    if reader.is_running:
        raise HTTPException(400, "A test is already running. Stop it before starting a new one.")

    session = models.TestSession(name=payload.name or f"Test {datetime.now(timezone.utc):%Y-%m-%d %H:%M}")
    db.add(session)
    db.commit()
    db.refresh(session)

    loop = asyncio.get_event_loop()
    queue: asyncio.Queue = asyncio.Queue()
    reader.start(loop, queue)

    _state["session_id"] = session.id
    _state["queue"] = queue
    _state["consumer_task"] = asyncio.create_task(_consume_queue(queue, session.id))

    await manager.broadcast({
        "type": "test_started",
        "session_id": session.id,
        "hardware_connected": reader.hardware_connected,
        "last_open_error": reader.last_open_error,
    })
    return session


@app.post("/api/test/stop", response_model=schemas.SessionOut)
async def stop_test(db: Session = Depends(get_db)):
    session_id = _state["session_id"]
    if not session_id or not reader.is_running:
        raise HTTPException(400, "No test is currently running.")

    reader.stop()
    if _state["queue"] is not None:
        await _state["queue"].put(None)  # sentinel to stop the consumer task
    if _state["consumer_task"] is not None:
        await _state["consumer_task"]

    session = db.query(models.TestSession).get(session_id)
    session.is_running = False
    session.ended_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(session)

    await manager.broadcast({"type": "test_stopped", "session_id": session_id})

    _state["session_id"] = None
    _state["queue"] = None
    _state["consumer_task"] = None
    return session


@app.get("/api/test/status", response_model=schemas.StatusOut)
def status(db: Session = Depends(get_db)):
    session = None
    latest = None
    if _state["session_id"] is not None:
        session = db.query(models.TestSession).get(_state["session_id"])
        latest = (
            db.query(models.Reading)
            .filter(models.Reading.session_id == _state["session_id"])
            .order_by(models.Reading.id.desc())
            .first()
        )
    cal = reader.calibration
    return schemas.StatusOut(
        running=reader.is_running,
        armed=reader.armed,
        commanded_throttle=reader.commanded_throttle,
        hardware_connected=reader.hardware_connected,
        last_open_error=reader.last_open_error,
        calibration=schemas.CalibrationOut(
            voltage_factor=cal["voltage"], current_factor=cal["current"], thrust_factor=cal["thrust"]
        ),
        session=session,
        latest=latest,
    )


# ----------------------------------------------------------------------
# Motor control: arm / throttle / emergency stop.
# These write single-character commands over serial to the ESP32 firmware
# ('s', '+', '-', 'o') exactly as if you were typing them into its REPL.
# ----------------------------------------------------------------------
@app.post("/api/motor/arm")
async def arm_motor():
    if not reader.is_running:
        raise HTTPException(400, "Start a test first before arming the motor.")
    if reader.armed:
        raise HTTPException(400, "Motor is already armed.")
    await asyncio.to_thread(reader.arm)
    await manager.broadcast({"type": "armed", "armed": True, "commanded_throttle": 0})
    return {"armed": True, "commanded_throttle": 0}


@app.post("/api/motor/throttle/step")
async def step_throttle(payload: schemas.ThrottleStepRequest):
    if not reader.is_running:
        raise HTTPException(400, "Start a test first.")
    if not reader.armed:
        raise HTTPException(400, "Arm the motor before changing throttle.")
    if payload.direction not in ("up", "down"):
        raise HTTPException(400, "direction must be 'up' or 'down'.")
    try:
        new_throttle = await asyncio.to_thread(reader.step, payload.direction)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    await manager.broadcast({"type": "throttle_set", "commanded_throttle": new_throttle})
    return {"commanded_throttle": new_throttle}


@app.post("/api/motor/estop")
async def emergency_stop():
    if not reader.is_running:
        raise HTTPException(400, "No test is currently running.")
    await asyncio.to_thread(reader.emergency_stop)
    await manager.broadcast({"type": "armed", "armed": False, "commanded_throttle": 0})
    return {"armed": False, "commanded_throttle": 0}


@app.get("/api/calibration", response_model=schemas.CalibrationOut)
def get_calibration():
    cal = reader.calibration
    return schemas.CalibrationOut(
        voltage_factor=cal["voltage"], current_factor=cal["current"], thrust_factor=cal["thrust"]
    )


@app.post("/api/calibration", response_model=schemas.CalibrationOut)
async def set_calibration(payload: schemas.CalibrationRequest):
    cal = await asyncio.to_thread(
        reader.set_calibration,
        voltage=payload.voltage_factor,
        current=payload.current_factor,
        thrust=payload.thrust_factor,
    )
    out = schemas.CalibrationOut(
        voltage_factor=cal["voltage"], current_factor=cal["current"], thrust_factor=cal["thrust"]
    )
    await manager.broadcast({"type": "calibration_updated", **out.model_dump()})
    return out


@app.get("/api/sessions", response_model=list[schemas.SessionOut])
def list_sessions(db: Session = Depends(get_db)):
    return db.query(models.TestSession).order_by(models.TestSession.id.desc()).limit(50).all()


@app.get("/api/readings/{session_id}", response_model=list[schemas.ReadingOut])
def get_readings(session_id: int, db: Session = Depends(get_db)):
    rows = (
        db.query(models.Reading)
        .filter(models.Reading.session_id == session_id)
        .order_by(models.Reading.id.asc())
        .all()
    )
    if not rows:
        raise HTTPException(404, "No readings found for that session.")
    return rows


@app.get("/api/download_csv/{session_id}")
def download_csv(session_id: int, db: Session = Depends(get_db)):
    rows = (
        db.query(models.Reading)
        .filter(models.Reading.session_id == session_id)
        .order_by(models.Reading.id.asc())
        .all()
    )
    if not rows:
        raise HTTPException(404, "No readings found for that session.")

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "timestamp", "elapsed_seconds", "throttle_percent", "voltage", "current",
        "power", "thrust", "efficiency", "rpm", "temperature",
        "esc_temperature", "battery_temperature", "propeller_direction",
    ])
    for r in rows:
        writer.writerow([
            r.timestamp, r.elapsed_seconds, r.throttle_percent, r.voltage, r.current,
            r.power, r.thrust, r.efficiency, r.rpm, r.temperature,
            r.esc_temperature, r.battery_temperature, r.propeller_direction,
        ])
    buf.seek(0)
    filename = f"motor_test_session_{session_id}.csv"
    return StreamingResponse(
        buf, media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.websocket("/ws/live")
async def ws_live(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # We don't expect incoming messages, but keep the connection alive.
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)


# ----------------------------------------------------------------------
# Serve the frontend (dashboard) as static files from the same server,
# so you only have to run one process.
# ----------------------------------------------------------------------
app.mount("/", StaticFiles(directory="../frontend", html=True), name="frontend")
