-- Optional: run this by hand if you'd rather create tables yourself instead
-- of letting the FastAPI app auto-create them on startup (it calls
-- Base.metadata.create_all() every time it boots, which is idempotent).

CREATE TABLE IF NOT EXISTS test_sessions (
    id SERIAL PRIMARY KEY,
    name VARCHAR(120),
    motor VARCHAR(120) DEFAULT 'A2212/6T 2200KV',
    esc VARCHAR(120) DEFAULT '30A',
    battery VARCHAR(120) DEFAULT '13.2V Li-Ion',
    started_at TIMESTAMPTZ DEFAULT now(),
    ended_at TIMESTAMPTZ,
    is_running BOOLEAN DEFAULT true
);

CREATE TABLE IF NOT EXISTS readings (
    id SERIAL PRIMARY KEY,
    session_id INTEGER REFERENCES test_sessions(id) ON DELETE CASCADE,
    timestamp TIMESTAMPTZ DEFAULT now(),
    elapsed_seconds DOUBLE PRECISION,
    throttle_percent DOUBLE PRECISION,
    voltage DOUBLE PRECISION,
    current DOUBLE PRECISION,
    power DOUBLE PRECISION,
    thrust DOUBLE PRECISION,
    efficiency DOUBLE PRECISION,
    rpm DOUBLE PRECISION,
    temperature DOUBLE PRECISION,
    esc_temperature DOUBLE PRECISION,
    battery_temperature DOUBLE PRECISION,
    propeller_direction VARCHAR(20)
);

CREATE INDEX IF NOT EXISTS idx_readings_session_id ON readings(session_id);
