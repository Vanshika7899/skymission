const API_BASE = ""; // same origin as the server serving this page
const MAX_POINTS = 200; // rolling window per line chart

let currentSessionId = null;
let sessionStartMs = null;
let logTimerInterval = null;
let ws = null;
let isArmed = false;

// ---------------- Chart.js availability guard ----------------
// If every CDN in index.html's loader failed (e.g. no internet on this
// machine / firewall), `Chart` won't exist. Rather than crash the whole
// script (which would also break Start/Arm/Throttle button wiring), fall
// back to harmless stub chart objects and show a banner explaining why
// the graphs are empty.
const CHARTS_AVAILABLE = typeof Chart !== "undefined" && !window.CHART_LOAD_FAILED;

function makeStubChart() {
  return { data: { datasets: [{ data: [] }] }, update: () => {} };
}

function baseLineOptions(yLabel) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    parsing: false,
    scales: {
      x: {
        type: "linear",
        title: { display: true, text: "Time (s)", color: "#6b7688" },
        grid: { color: "rgba(255,255,255,0.05)" },
      },
      y: {
        title: { display: true, text: yLabel, color: "#6b7688" },
        grid: { color: "rgba(255,255,255,0.06)" },
      },
    },
    plugins: { legend: { display: false } },
  };
}

function makeLineChart(canvasId, color, yLabel) {
  const ctx = document.getElementById(canvasId).getContext("2d");
  return new Chart(ctx, {
    type: "line",
    data: {
      datasets: [{
        data: [],
        borderColor: color,
        backgroundColor: color + "22",
        borderWidth: 2,
        pointRadius: 0,
        tension: 0.25,
        fill: true,
      }],
    },
    options: baseLineOptions(yLabel),
  });
}

let chartVoltage, chartThrust, chartCurrent, chartTemp, chartEfficiency, chartPowerThrust;

function pushPoint(chart, x, y) {
  if (y === null || y === undefined) return;
  const ds = chart.data.datasets[0].data;
  ds.push({ x, y });
  if (ds.length > MAX_POINTS) ds.shift();
  chart.update("none");
}

function pushScatter(chart, x, y) {
  const ds = chart.data.datasets[0].data;
  ds.push({ x, y });
  if (ds.length > MAX_POINTS) ds.shift();
  chart.update("none");
}

function resetCharts() {
  [chartVoltage, chartThrust, chartCurrent, chartTemp, chartEfficiency, chartPowerThrust].forEach((c) => {
    c.data.datasets[0].data = [];
    c.update("none");
  });
}

// ---------------- Stat cards ----------------
function fmt(v, digits = 2) {
  return v === null || v === undefined ? "--" : Number(v).toFixed(digits);
}

function updateCards(r) {
  document.getElementById("valVoltage").textContent = fmt(r.voltage, 2);
  document.getElementById("valCurrent").textContent = fmt(r.current, 2);
  document.getElementById("valThrust").textContent = fmt(r.thrust, 1);
  document.getElementById("valTemp").textContent = r.temperature ?? "--";
  document.getElementById("valRpm").textContent = r.rpm ?? "--";
  document.getElementById("valPower").textContent = fmt(r.power, 2);
  document.getElementById("valEfficiency").textContent = fmt(r.efficiency, 2);
}

function resetCards() {
  document.getElementById("valVoltage").textContent = "0.00";
  document.getElementById("valCurrent").textContent = "0.00";
  document.getElementById("valThrust").textContent = "0.0";
  document.getElementById("valTemp").textContent = "--";
  document.getElementById("valRpm").textContent = "--";
  document.getElementById("valPower").textContent = "0.00";
  document.getElementById("valEfficiency").textContent = "0.00";
}

function feedCharts(r) {
  const t = r.elapsed_seconds ?? 0;
  pushPoint(chartVoltage, t, r.voltage);
  pushPoint(chartThrust, t, r.thrust);
  pushPoint(chartCurrent, t, r.current);
  pushPoint(chartTemp, t, r.temperature);
  pushPoint(chartEfficiency, t, r.efficiency);
  pushScatter(chartPowerThrust, r.thrust, r.power);
}

// ---------------- Status / logging UI ----------------
function setRunningUI(running) {
  const pill = document.getElementById("statusPill");
  const text = document.getElementById("statusText");
  const logDot = document.getElementById("logDot");
  const logText = document.getElementById("logText");

  document.getElementById("btnStart").disabled = running;
  document.getElementById("btnStop").disabled = !running;
  document.getElementById("btnCsv").disabled = !currentSessionId;
  document.getElementById("btnArm").disabled = !running || isArmed;
  document.getElementById("btnEstop").disabled = !running;
  if (!running) setArmedUI(false);

  if (running) {
    pill.classList.add("live");
    text.textContent = "Live";
    logDot.classList.add("on");
    logText.textContent = "Logging...";
    if (!logTimerInterval) {
      sessionStartMs = sessionStartMs || Date.now();
      logTimerInterval = setInterval(updateTimer, 1000);
    }
  } else {
    pill.classList.remove("live");
    text.textContent = "Idle";
    logDot.classList.remove("on");
    logText.textContent = "Idle";
    clearInterval(logTimerInterval);
    logTimerInterval = null;
  }
}

function setArmedUI(armed, throttle = 0) {
  isArmed = armed;
  const pill = document.getElementById("armedPill");
  const text = document.getElementById("armedText");
  const btnArm = document.getElementById("btnArm");
  const btnUp = document.getElementById("btnStepUp");
  const btnDown = document.getElementById("btnStepDown");

  pill.classList.toggle("on", armed);
  text.textContent = armed ? "Armed" : "Disarmed";
  btnUp.disabled = !armed;
  btnDown.disabled = !armed;
  btnArm.disabled = armed || document.getElementById("btnStop").disabled;

  document.getElementById("throttleReadout").textContent = `${throttle}%`;
}

function setHardwareBadge(running, hardwareConnected, errorMsg) {
  const pill = document.getElementById("hwPill");
  const text = document.getElementById("hwText");
  if (!running) {
    pill.style.display = "none";
    return;
  }
  pill.style.display = "inline-flex";
  if (hardwareConnected) {
    pill.className = "hw-pill real";
    text.textContent = "🔌 Real Hardware";
    pill.title = "";
  } else {
    pill.className = "hw-pill sim";
    text.textContent = "🧪 Simulated (not talking to your ESP32)";
    pill.title = errorMsg ? `Serial open failed: ${errorMsg}` : "SIMULATE=true in .env";
  }
}

function updateTimer() {
  const elapsed = Math.floor((Date.now() - sessionStartMs) / 1000);
  const hh = String(Math.floor(elapsed / 3600)).padStart(2, "0");
  const mm = String(Math.floor((elapsed % 3600) / 60)).padStart(2, "0");
  const ss = String(elapsed % 60).padStart(2, "0");
  document.getElementById("logTimer").textContent = `${hh}:${mm}:${ss}`;
}

function setCalibrationInputs(cal) {
  if (!cal) return;
  document.getElementById("calVoltage").value = cal.voltage_factor.toFixed(2);
  document.getElementById("calCurrent").value = cal.current_factor.toFixed(2);
  document.getElementById("calThrust").value = cal.thrust_factor.toFixed(2);
}

// ---------------- WebSocket ----------------
function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/live`);

  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    if (msg.type === "reading") {
      updateCards(msg.data);
      feedCharts(msg.data);
    } else if (msg.type === "test_started") {
      currentSessionId = msg.session_id;
      sessionStartMs = Date.now();
      resetCharts();
      resetCards();
      setRunningUI(true);
      setHardwareBadge(true, msg.hardware_connected, msg.last_open_error);
    } else if (msg.type === "test_stopped") {
      setRunningUI(false);
      setHardwareBadge(false);
      resetCards();
      document.getElementById("btnCsv").disabled = !currentSessionId;
    } else if (msg.type === "armed") {
      setArmedUI(msg.armed, msg.commanded_throttle ?? 0);
    } else if (msg.type === "throttle_set") {
      isArmed = true;
      document.getElementById("throttleReadout").textContent = `${msg.commanded_throttle}%`;
    } else if (msg.type === "calibration_updated") {
      setCalibrationInputs(msg);
    }
  };

  ws.onclose = () => setTimeout(connectWebSocket, 2000); // auto-reconnect
}

// ---------------- Everything below touches the DOM, so it only runs once
// the document is actually ready (this script can be injected dynamically
// by the Chart.js loader in index.html, which may run before parsing
// finishes). ----------------
function boot() {
  if (!CHARTS_AVAILABLE) {
    console.warn("Chart.js not available — dashboard will run without live graphs.");
    const banner = document.createElement("div");
    banner.style.cssText =
      "background:#3b1d1d;border:1px solid #7f1d1d;color:#fca5a5;padding:10px 16px;" +
      "border-radius:10px;margin-bottom:14px;font-family:'Rajdhani',sans-serif;font-size:14px;";
    banner.textContent =
      "⚠ Charts library could not be loaded (no internet reaching the CDN?). " +
      "All controls and live readouts below still work — see the README for how to " +
      "install Chart.js locally to fix the graphs.";
    document.body.insertBefore(banner, document.body.firstChild);
  }

  if (CHARTS_AVAILABLE) {
    Chart.defaults.color = "#8b96ac";
    Chart.defaults.font.family = "'JetBrains Mono', monospace";
    Chart.defaults.font.size = 11;
  }

  chartVoltage = CHARTS_AVAILABLE ? makeLineChart("chartVoltage", "#3b82f6", "Voltage (V)") : makeStubChart();
  chartThrust = CHARTS_AVAILABLE ? makeLineChart("chartThrust", "#22d3ee", "Thrust (g)") : makeStubChart();
  chartCurrent = CHARTS_AVAILABLE ? makeLineChart("chartCurrent", "#34d399", "Current (A)") : makeStubChart();
  chartTemp = CHARTS_AVAILABLE ? makeLineChart("chartTemp", "#f472b6", "Temperature (°C)") : makeStubChart();
  chartEfficiency = CHARTS_AVAILABLE ? makeLineChart("chartEfficiency", "#a78bfa", "Efficiency (g/W)") : makeStubChart();
  chartPowerThrust = CHARTS_AVAILABLE
    ? new Chart(document.getElementById("chartPowerThrust").getContext("2d"), {
        type: "scatter",
        data: {
          datasets: [{
            label: "Power vs Thrust",
            data: [],
            backgroundColor: "#fbbf24",
            pointRadius: 4,
            pointHoverRadius: 6,
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          scales: {
            x: { title: { display: true, text: "Thrust (g)", color: "#6b7688" }, grid: { color: "rgba(255,255,255,0.05)" } },
            y: { title: { display: true, text: "Power (W)", color: "#6b7688" }, grid: { color: "rgba(255,255,255,0.06)" } },
          },
          plugins: { legend: { display: false } },
        },
      })
    : makeStubChart();

  // ---------------- Button handlers ----------------
  document.getElementById("btnStart").addEventListener("click", async () => {
    try {
      const res = await fetch(`${API_BASE}/api/test/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!res.ok) {
        const err = await res.json();
        alert(err.detail || "Could not start test.");
        return;
      }
      const session = await res.json();
      currentSessionId = session.id;
      sessionStartMs = Date.now();
      resetCharts();
      resetCards();
      setRunningUI(true);
      try {
        const statusRes = await fetch(`${API_BASE}/api/test/status`);
        const status = await statusRes.json();
        setHardwareBadge(true, status.hardware_connected, status.last_open_error);
      } catch (e) { /* WS broadcast will catch it up if this fails */ }
    } catch (e) {
      alert("Could not reach the backend. Is it running?");
    }
  });

  document.getElementById("btnStop").addEventListener("click", async () => {
    try {
      const res = await fetch(`${API_BASE}/api/test/stop`, { method: "POST" });
      if (!res.ok) {
        const err = await res.json();
        alert(err.detail || "Could not stop test.");
        return;
      }
      setRunningUI(false);
      setHardwareBadge(false);
      resetCards();
      document.getElementById("btnCsv").disabled = !currentSessionId;
    } catch (e) {
      alert("Could not reach the backend.");
    }
  });

  document.getElementById("btnCsv").addEventListener("click", () => {
    if (!currentSessionId) return;
    window.location = `${API_BASE}/api/download_csv/${currentSessionId}`;
  });

  document.getElementById("btnArm").addEventListener("click", async () => {
    try {
      const res = await fetch(`${API_BASE}/api/motor/arm`, { method: "POST" });
      if (!res.ok) {
        const err = await res.json();
        alert(err.detail || "Could not arm motor.");
        return;
      }
      const data = await res.json();
      setArmedUI(true, data.commanded_throttle ?? 0);
    } catch (e) {
      alert("Could not reach the backend.");
    }
  });

  document.getElementById("btnEstop").addEventListener("click", async () => {
    try {
      const res = await fetch(`${API_BASE}/api/motor/estop`, { method: "POST" });
      if (!res.ok) {
        const err = await res.json();
        alert(err.detail || "Could not stop motor.");
        return;
      }
      setArmedUI(false, 0);
    } catch (e) {
      alert("Could not reach the backend.");
    }
  });

  // ---------------- Throttle step buttons (+ / -), one 5% step per click ----------------
  async function sendStep(direction) {
    if (!isArmed) return;
    try {
      const res = await fetch(`${API_BASE}/api/motor/throttle/step`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ direction }),
      });
      if (!res.ok) {
        const err = await res.json();
        alert(err.detail || "Could not change throttle.");
        return;
      }
      const data = await res.json();
      document.getElementById("throttleReadout").textContent = `${data.commanded_throttle}%`;
    } catch (e) {
      alert("Could not reach the backend.");
    }
  }
  document.getElementById("btnStepUp").addEventListener("click", () => sendStep("up"));
  document.getElementById("btnStepDown").addEventListener("click", () => sendStep("down"));

  // ---------------- Calibration panel ----------------
  document.getElementById("btnCalToggle").addEventListener("click", () => {
    const panel = document.getElementById("calPanel");
    panel.style.display = panel.style.display === "none" ? "flex" : "none";
  });

  document.getElementById("btnCalSave").addEventListener("click", async () => {
    const voltage_factor = parseFloat(document.getElementById("calVoltage").value);
    const current_factor = parseFloat(document.getElementById("calCurrent").value);
    const thrust_factor = parseFloat(document.getElementById("calThrust").value);
    const statusEl = document.getElementById("calStatus");
    try {
      const res = await fetch(`${API_BASE}/api/calibration`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ voltage_factor, current_factor, thrust_factor }),
      });
      if (!res.ok) {
        const err = await res.json();
        statusEl.textContent = err.detail || "Failed to save.";
        statusEl.style.color = "#ef4444";
        return;
      }
      const cal = await res.json();
      setCalibrationInputs(cal);
      statusEl.textContent = "✓ Saved — applies to new readings immediately.";
      statusEl.style.color = "#22c55e";
      setTimeout(() => { statusEl.textContent = ""; }, 4000);
    } catch (e) {
      statusEl.textContent = "Could not reach the backend.";
      statusEl.style.color = "#ef4444";
    }
  });

  // ---------------- Init: check for a test already running on load ----------------
  async function init() {
    try {
      const res = await fetch(`${API_BASE}/api/test/status`);
      const status = await res.json();
      setCalibrationInputs(status.calibration);
      if (status.session) {
        currentSessionId = status.session.id;
        document.getElementById("btnCsv").disabled = false;
      }
      if (status.running) {
        sessionStartMs = new Date(status.session.started_at).getTime();
        setRunningUI(true);
        setArmedUI(status.armed, status.commanded_throttle ?? 0);
        setHardwareBadge(true, status.hardware_connected, status.last_open_error);
        // Backfill charts with everything captured so far this session
        const rReadings = await fetch(`${API_BASE}/api/readings/${status.session.id}`);
        if (rReadings.ok) {
          const readings = await rReadings.json();
          readings.forEach((r) => feedCharts(r));
          if (readings.length) updateCards(readings[readings.length - 1]);
        }
      } else if (status.latest) {
        updateCards(status.latest);
      }
    } catch (e) {
      console.warn("Backend not reachable yet:", e);
    }
    connectWebSocket();
  }

  init();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
