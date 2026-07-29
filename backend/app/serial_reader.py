"""
Talks to the ESP32 test-bench firmware over serial in both directions:

READ  — parses telemetry lines the firmware prints every ~500ms:
    Throttle: 15% | V: 13.35 V | A: 0.06 A | W: 0.82 W | Thrust: 2337.5 g | Temp: 27.30°C | RPM: 4210

WRITE — sends single-character commands the firmware's REPL loop listens for:
    's'  -> ARM (throttle resets to 0, duty goes to idle/zero position)
    '+'  -> step throttle up by 5%   (only takes effect once armed)
    '-'  -> step throttle down by 5%
    'o'  -> EMERGENCY STOP / disarm (throttle back to 0 immediately)

The firmware reads one character per ~500ms loop iteration (non-blocking
poll). The dashboard's +/- throttle buttons send exactly one character per
click, mirroring manual keypresses 1:1 (no multi-step bursts needed).

If no ESP32 is connected (or SIMULATE=true in .env), commands instead drive
an in-process simulation so the whole app can be tested without hardware.

IMPORTANT: whether we're *actually* talking to real hardware for a given
run depends on more than the SIMULATE setting — opening the port can fail
at runtime (wrong COM port, or another program such as Thonny already has
it open) and we fall back to simulation automatically. `self._simulating`
tracks what's *actually* happening this run (checked by every command
method below), while `self.hardware_connected` exposes that truth to the
REST API/UI so a silent fallback is never invisible to the user.

CALIBRATION FACTORS: the firmware bakes its own calibration constants in at
flash time (thrust_calibration, voltage_calibration, the current lookup
table). Changing those requires editing and re-uploading the firmware. To
let you fine-tune readings live from the dashboard without re-flashing,
`self.calibration` holds simple multipliers applied *after* parsing, on top
of whatever the firmware already reports — e.g. corrected_voltage =
raw_voltage * calibration["voltage"]. Power and efficiency are always
recomputed from the corrected values so everything stays internally
consistent.
"""
import re
import time
import random
import threading
import asyncio

from app.config import settings

LINE_PATTERN = re.compile(
    r"Throttle:\s*(?P<throttle>\d+)%\s*\|\s*"
    r"V:\s*(?P<voltage>[\d.]+)\s*V\s*\|\s*"
    r"A:\s*(?P<current>[\d.]+)\s*A\s*\|\s*"
    r"W:\s*(?P<power>[\d.]+)\s*W\s*\|\s*"
    r"Thrust:\s*(?P<thrust>-?[\d.]+)\s*g"
    r"(?:\s*\|\s*Temp:\s*(?P<temperature>[\d.]+)[^\d|]*\|\s*RPM:\s*(?P<rpm>[\d.]+))?"
)

THROTTLE_STEP = 5


def _parse_line(line: str):
    match = LINE_PATTERN.search(line)
    if not match:
        return None
    d = match.groupdict()
    throttle = float(d["throttle"])
    voltage = float(d["voltage"])
    current = float(d["current"])
    power = float(d["power"])
    # Un-tared load cells can drift slightly negative at idle; that's noise,
    # not real negative thrust, so clamp it for display/storage.
    thrust = max(0.0, float(d["thrust"]))
    # Temp/RPM are only present if the firmware actually running on the
    # board is the newer version with those sensors wired in — older
    # firmware simply doesn't print them, and that's fine, not an error.
    temperature = float(d["temperature"]) if d.get("temperature") is not None else None
    rpm = float(d["rpm"]) if d.get("rpm") is not None else None
    efficiency = round(thrust / power, 3) if power > 0 else 0.0

    return {
        "throttle_percent": throttle,
        "voltage": voltage,
        "current": current,
        "power": power,
        "thrust": thrust,
        "efficiency": efficiency,
        "rpm": rpm,
        "temperature": temperature,
        "esc_temperature": None,
        "battery_temperature": None,
        "propeller_direction": "CLOCKWISE",
    }


class SerialReader:
    def __init__(self):
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._start_time = None
        self._serial = None  # pyserial.Serial instance, real mode only
        self._cmd_lock = threading.Lock()

        # What's ACTUALLY happening this run (see module docstring) —
        # always check this, never settings.SIMULATE directly, once start()
        # has run.
        self._simulating = True
        self.last_open_error: str | None = None

        # Bookkeeping used by both real and simulated modes so the REST API
        # always has an answer for "are we armed / at what throttle" even
        # though the firmware itself doesn't echo that back explicitly.
        self.armed = False
        self.commanded_throttle = 0

        # Simulation-only live state
        self._sim_armed = False
        self._sim_throttle = 0

        # Live-adjustable post-processing calibration multipliers (see
        # module docstring). 1.0 = trust the firmware's own numbers as-is.
        self.calibration = {"voltage": 1.0, "current": 1.0, "thrust": 1.0}
        self._cal_lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def hardware_connected(self) -> bool:
        """True only if this run is actually talking to a real serial port."""
        return self.is_running and not self._simulating

    def set_calibration(self, voltage=None, current=None, thrust=None):
        with self._cal_lock:
            if voltage is not None:
                self.calibration["voltage"] = float(voltage)
            if current is not None:
                self.calibration["current"] = float(current)
            if thrust is not None:
                self.calibration["thrust"] = float(thrust)
            return dict(self.calibration)

    def _apply_calibration(self, sample: dict) -> dict:
        with self._cal_lock:
            cal = dict(self.calibration)
        sample["voltage"] = round(sample["voltage"] * cal["voltage"], 3)
        sample["current"] = round(sample["current"] * cal["current"], 3)
        sample["thrust"] = round(sample["thrust"] * cal["thrust"], 2)
        sample["power"] = round(sample["voltage"] * sample["current"], 2)
        sample["efficiency"] = round(sample["thrust"] / sample["power"], 3) if sample["power"] > 0 else 0.0
        return sample

    # ---------------- lifecycle ----------------
    def start(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
        if self.is_running:
            return
        self._stop_event.clear()
        self._start_time = time.monotonic()
        self.armed = False
        self.commanded_throttle = 0
        self._sim_armed = False
        self._sim_throttle = 0
        self.last_open_error = None

        if settings.SIMULATE:
            self._simulating = True
            self._thread = threading.Thread(
                target=self._run_simulation, args=(loop, queue), daemon=True
            )
        else:
            import serial  # pyserial, imported lazily
            try:
                self._serial = serial.Serial(settings.SERIAL_PORT, settings.SERIAL_BAUD, timeout=1)
                self._simulating = False
                print(f"[SerialReader] Connected to real hardware on {settings.SERIAL_PORT}.")
            except Exception as exc:
                self.last_open_error = str(exc)
                print(f"[SerialReader] Could not open {settings.SERIAL_PORT}: {exc}")
                print(
                    "[SerialReader] Falling back to SIMULATION mode. Common causes: "
                    "wrong SERIAL_PORT, or another program (Thonny / Arduino Serial "
                    "Monitor / PuTTY) still has that port open — only one program can "
                    "hold a COM port at a time."
                )
                self._serial = None
                self._simulating = True
                self._thread = threading.Thread(
                    target=self._run_simulation, args=(loop, queue), daemon=True
                )
                self._thread.start()
                return
            self._thread = threading.Thread(
                target=self._run_serial, args=(loop, queue), daemon=True
            )
        self._thread.start()

    def stop(self):
        # Safety first: always try to zero the throttle / disarm before we
        # tear the connection down.
        try:
            self.emergency_stop()
        except Exception:
            pass
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._thread = None
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
            self._serial = None

    # ---------------- commands (arm / throttle / e-stop) ----------------
    def _write_char(self, ch: str):
        if self._simulating or self._serial is None:
            return
        with self._cmd_lock:
            self._serial.write(ch.encode())

    def arm(self):
        self._write_char("s")
        self.armed = True
        self.commanded_throttle = 0
        if self._simulating:
            self._sim_armed = True
            self._sim_throttle = 0

    def emergency_stop(self):
        self._write_char("o")
        self.armed = False
        self.commanded_throttle = 0
        if self._simulating:
            self._sim_armed = False
            self._sim_throttle = 0

    def step(self, direction: str):
        """Sends exactly one '+' or '-' character, matching a single manual
        keypress on the firmware — used by the dashboard's step buttons."""
        if not self.armed:
            raise RuntimeError("Motor is not armed. Arm it before changing throttle.")
        if direction not in ("up", "down"):
            raise ValueError("direction must be 'up' or 'down'")

        if direction == "up" and self.commanded_throttle < 100:
            self._write_char("+")
            self.commanded_throttle = min(100, self.commanded_throttle + THROTTLE_STEP)
            if self._simulating:
                self._sim_throttle = min(100, self._sim_throttle + THROTTLE_STEP)
        elif direction == "down" and self.commanded_throttle > 0:
            self._write_char("-")
            self.commanded_throttle = max(0, self.commanded_throttle - THROTTLE_STEP)
            if self._simulating:
                self._sim_throttle = max(0, self._sim_throttle - THROTTLE_STEP)

        return self.commanded_throttle

    # ---------------- real hardware reader ----------------
    def _run_serial(self, loop, queue):
        ser = self._serial
        lines_seen = 0
        lines_parsed = 0
        last_report = time.monotonic()
        while not self._stop_event.is_set():
            try:
                raw_bytes = ser.readline()
            except Exception as exc:
                print(f"[SerialReader] Read error: {exc}")
                time.sleep(0.5)
                continue

            if not raw_bytes:
                continue  # just the 1s read timeout expiring with nothing received

            raw = raw_bytes.decode(errors="ignore").strip()
            if not raw:
                continue

            lines_seen += 1
            parsed = _parse_line(raw)
            if parsed is None:
                # Print the first few unmatched lines verbatim so it's easy
                # to see exactly what the board is sending (boot/calibration
                # text is expected here; if telemetry lines show up here too
                # and never parse, the LINE_PATTERN regex needs adjusting to
                # match your firmware's actual print format).
                if lines_seen <= 15 or lines_seen % 50 == 0:
                    print(f"[SerialReader] Line did not match telemetry pattern: {raw!r}")
                continue

            lines_parsed += 1
            parsed = self._apply_calibration(parsed)
            parsed["elapsed_seconds"] = round(time.monotonic() - self._start_time, 2)
            loop.call_soon_threadsafe(queue.put_nowait, parsed)

            now = time.monotonic()
            if now - last_report > 5:
                print(f"[SerialReader] {lines_parsed}/{lines_seen} lines parsed successfully so far.")
                last_report = now

    # ---------------- simulation ----------------
    def _run_simulation(self, loop, queue):
        voltage = 13.9
        while not self._stop_event.is_set():
            throttle = self._sim_throttle if self._sim_armed else 0

            voltage = max(11.0, voltage - random.uniform(0.0, 0.01) - (throttle / 100) * 0.01)
            if throttle == 0:
                current = round(random.uniform(0.02, 0.05), 2)
            else:
                current = round(0.05 + (throttle / 100) * 18 + random.uniform(-0.1, 0.1), 2)
                current = max(0.02, current)
            power = round(voltage * current, 2)
            thrust = 0.0 if throttle == 0 else round(50 + (throttle / 100) ** 1.4 * 3000 + random.uniform(-15, 15), 1)
            rpm = 0.0 if throttle == 0 else round(1200 + (throttle / 100) * 8000 + random.uniform(-50, 50), 0)
            temperature = round(26.5 + (throttle / 100) * 8 + random.uniform(-0.3, 0.3), 2)
            efficiency = round(thrust / power, 3) if power > 0 else 0.0

            sample = {
                "throttle_percent": throttle,
                "voltage": round(voltage, 2),
                "current": current,
                "power": power,
                "thrust": thrust,
                "efficiency": efficiency,
                "rpm": rpm,
                "temperature": temperature,
                "esc_temperature": None,
                "battery_temperature": None,
                "propeller_direction": "CLOCKWISE",
            }
            sample = self._apply_calibration(sample)
            sample["elapsed_seconds"] = round(time.monotonic() - self._start_time, 2)
            loop.call_soon_threadsafe(queue.put_nowait, sample)
            time.sleep(0.5)


reader = SerialReader()
