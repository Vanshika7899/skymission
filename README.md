# SkyMission Technologies — Motor Test Bench

Full-stack dashboard for your drone motor test bench: FastAPI backend that
talks to your ESP32 (MicroPython) firmware over serial — both reading its
telemetry and sending it arm/throttle/stop commands — stores everything in
PostgreSQL, and streams it live to a dark, neon dashboard with all 6
required charts plus manual motor control.

## How it matches your firmware

Your firmware prints telemetry every ~500ms, now including real temperature
(MLX90614) and RPM (IR interrupt sensor):
```
Throttle: 15% | V: 13.35 V | A: 0.06 A | W: 0.82 W | Thrust: 2337.5 g | Temp: 27.30°C | RPM: 4210
```
and listens for single-character commands on serial input:
| Key | Action |
|---|---|
| `s` | Arm (throttle resets to 0) |
| `+` | Step throttle up 5% (only while armed) |
| `-` | Step throttle down 5% |
| `o` | Emergency stop / disarm |

The dashboard's throttle **+ / − buttons** send exactly one character per
click — a 1:1 match to a manual keypress, no bursts or ambiguity.

### Calibration factors (no re-flashing needed)
Your firmware bakes calibration constants in at flash time
(`thrust_calibration`, `voltage_calibration`, the current lookup table).
Changing those means editing the `.py` file and re-uploading. To let you
fine-tune readings live, the dashboard has a **⚙ Calibration** panel with
three multipliers (Voltage / Current / Thrust) applied *on top of* whatever
the firmware reports — e.g. `corrected_voltage = raw_voltage × factor`.
Power and Efficiency are always recomputed from the corrected values, so
everything stays consistent. Defaults are `1.00` (trust the firmware as-is).
These are backend-side, not firmware-side — they don't touch your ESP32 at
all, so they take effect instantly and reset to `1.00` if you restart the
backend (unless you save different defaults in the code).

## What's included

```
motor_test_bench/
├── backend/
│   ├── app/
│   │   ├── main.py            # FastAPI app: REST endpoints + WebSocket
│   │   ├── serial_reader.py   # Parses telemetry, sends s/+/-/o, calibration
│   │   ├── models.py          # SQLAlchemy tables: test_sessions, readings
│   │   ├── schemas.py         # Pydantic response models
│   │   ├── database.py        # PostgreSQL connection
│   │   ├── websocket_manager.py
│   │   └── config.py          # Reads .env
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── index.html             # Dashboard markup
│   ├── css/style.css          # Dark neon theme
│   └── js/app.js              # WebSocket client, charts, button logic
├── database/schema.sql        # Raw SQL if you want to create tables by hand
└── docker-compose.yml         # Optional: spins up Postgres in a container
```

## 1. Database

You said PostgreSQL is already set up — good, you just need a database and
credentials:

```sql
CREATE DATABASE motor_test_bench;
```

Tables are created automatically the first time the backend starts (via
`Base.metadata.create_all`), so you normally don't need to run
`database/schema.sql` manually — it's there for reference or if you'd rather
create the schema yourself.

## 2. Backend setup

```bash
cd backend
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edit .env: set DB_USER / DB_PASSWORD / DB_NAME to match your Postgres setup,
# and set SERIAL_PORT to your ESP32's port (e.g. COM5 or /dev/ttyUSB0).
```

While you're wiring things up, leave `SIMULATE=true` in `.env` — the
backend will generate realistic fake telemetry and respond to Arm/Throttle/
E-Stop the same way real hardware would, so you can confirm the whole
pipeline (DB writes, live charts, motor controls, CSV export) works before
touching hardware. Once your ESP32 is plugged in on the right port and
running the test-bench script, set `SIMULATE=false`.

**Important:** your firmware script needs to already be running on the
ESP32 (past the `=== TEST BENCH READY ===` line) and connected on
`SERIAL_PORT` before you click **Start Test** — the backend just opens that
serial port and starts talking to whatever is already listening on it.

Run the backend:

```bash
uvicorn app.main:app --reload --port 8000
```

The backend also serves the frontend, so opening
**http://localhost:8000** in your browser shows the full dashboard —
one process, nothing else to run.

## 3. Using the dashboard

- **Start Test** — opens the serial connection, creates a session row in
  PostgreSQL, and starts logging telemetry. The motor is *not* armed yet.
- **Arm Motor** — sends `s`. Once armed, the throttle +/− buttons become usable.
- **Throttle + / −** — each click sends exactly one 5% step, matching a
  single keypress on your firmware.
- **⚙ Calibration** — opens a panel with Voltage/Current/Thrust correction
  factors (see "Calibration factors" above). Save applies immediately.
- **Emergency Stop** — sends `o` immediately: zero throttle, disarmed. Always
  available the moment a test is running.
- **Stop Test** — safety-disarms (sends `o`) then closes the session and the
  serial connection.
- **Download CSV** — streams every reading from the current session as a
  CSV file (works right after stopping, or mid-test).
- Charts update live over WebSocket as data arrives; if you refresh the page
  mid-test, it reconnects and backfills charts + arm/throttle state from the
  database so you don't lose the in-progress run.

The live readouts are grouped into three panels:
- **Core Readings** — Voltage, Current, Thrust
- **Sensors** — Temperature (MLX90614), RPM (IR interrupt)
- **Performance** — Power, Efficiency (= Thrust / Power)

## 4. The 6 required charts

All driven from the same `readings` table:

| Chart | Type | X | Y |
|---|---|---|---|
| Voltage vs Time | line | elapsed_seconds | voltage |
| Thrust vs Time | line | elapsed_seconds | thrust |
| Power vs Thrust | **scatter** | thrust | power |
| Current vs Time | line | elapsed_seconds | current |
| Temperature vs Time | line | elapsed_seconds | temperature |
| Efficiency vs Time | line | elapsed_seconds | efficiency (= thrust / power) |

## 5. Fields no longer / not applicable

RPM and Temperature are now real sensor readings (MLX90614 + IR interrupt),
parsed directly from your serial line. ESC temperature and battery
temperature aren't measured by your current hardware, so those DB
columns stay `null` and don't appear in the UI — add a sensor and a
matching regex group in `serial_reader.py`'s `LINE_PATTERN` /
`_parse_line()` if you wire one up later, no other changes needed.

## 6. Troubleshooting

### Charts are blank (no lines, no axis numbers)
This almost always means the **Chart.js library failed to load** — usually
because the machine has no internet access to reach the CDN, or a firewall
blocks it. The dashboard now tries 3 different CDNs in a row
(`index.html`'s loader script) and, if all fail, shows a red banner and
disables just the charts — everything else (Start Test, Arm, throttle
slider, live numeric readouts, CSV export) keeps working.

To fix the charts themselves on a fully offline machine:
1. On any machine with internet, download
   `https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js`.
2. Save it as `frontend/js/vendor/chart.umd.min.js`.
3. In `frontend/index.html`, replace the CDN loader `<script>` block with:
   ```html
   <script src="js/vendor/chart.umd.min.js"></script>
   <script src="js/app.js"></script>
   ```
Open the browser console (F12 → Console tab) to confirm — it'll print a
warning if Chart.js didn't load, or show the real network error if a CDN
request failed outright.

### Motor works when you type commands into Thonny, but not from the dashboard
This means your firmware and wiring are fine — the problem is specifically
that the backend never actually opened your real serial port for that run,
and **silently fell back to simulation** instead. Signs of this: no ESC arm
beep, throttle % changes in the UI but nothing physically happens, and
thrust/current/voltage look like a flat idle baseline instead of real
sensor readings.

The single most common cause: **another program still has the COM port
open.** Windows only allows one program to hold a serial port at a time. If
Thonny (or Arduino Serial Monitor, PuTTY, etc.) is still connected to the
board, the backend's connection attempt fails and it quietly falls back.

The dashboard now shows this explicitly — look for a badge next to the
Live/Idle status pill once a test is running:
- **🔌 Real Hardware** (green) — actually connected to your ESP32
- **🧪 Simulated** (amber) — NOT talking to your board; hover it for the
  underlying error message

To fix:
1. Fully close/disconnect Thonny (or whatever else touched that port).
2. Confirm `SIMULATE=false` and `SERIAL_PORT` in `.env` match the real
   port (Device Manager → Ports).
3. Restart the backend (`.env` is only read on startup).
4. Power-cycle the ESP32 so it's freshly running the firmware.
5. Start Test — check the badge, and check the backend terminal for a line
   like `[SerialReader] Connected to real hardware on COM10.` If instead
   you see `Could not open COM10: ...`, that error text tells you exactly
   why (port busy, port doesn't exist, permissions, etc.).

### Clicking "Start Test" doesn't spin the motor
This is expected — **Start Test only opens the serial connection and
begins logging data to PostgreSQL; it does not arm or spin the motor.**
To actually run the motor:
1. Click **Start Test**.
2. Click **Arm Motor** (sends `s` to the firmware).
3. Move the **Throttle slider** and release it — that sends the `+`/`-`
   commands to ramp up.

If the motor still doesn't respond after arming + setting throttle, check:
- **`SIMULATE` in `.env`** — if it's `true`, you're driving the simulator,
  not your hardware, by design. Set it to `false` once your ESP32 is
  connected and running the firmware.
- **The backend terminal output** when you click Start Test — if
  `SERIAL_PORT` is wrong or another program (Thonny, Arduino Serial
  Monitor, etc.) already has that port open, you'll see a line like
  `[SerialReader] Could not open COM5: ...` and it silently falls back to
  simulation. Only one program can hold a serial port open at a time.
- **The firmware must already be running** on the ESP32 (printed
  `=== TEST BENCH READY ===`) *before* you click Start Test — the backend
  just opens the port and starts talking to whatever's already listening.
- Double-check `SERIAL_PORT`/baud rate match your board and that the ESC is
  actually powered (battery connected, not just USB).

## 7. Safety notes

- The backend always sends the emergency-stop character (`o`) before
  closing the serial connection, whether you click Stop Test or just close
  the app — but a hard hardware kill switch is still worth keeping within
  reach while testing a spinning motor.
- Multiple browser tabs can watch the same test live (WebSocket broadcasts
  to all), but only send Arm/Throttle/E-Stop commands from one place at a
  time to avoid conflicting inputs.

## 8. Going further

- Tighten `CORS_ORIGINS` in `backend/app/config.py` before deploying anywhere
  public.
- `GET /api/sessions` lists past test runs if you want to build a history
  view later.
- Interactive API docs are auto-generated at **http://localhost:8000/docs**.

