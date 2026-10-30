const toggleButton = document.querySelector("#toggle-monitor");
const buttonLabel = document.querySelector("#button-label");
const sensorFrame = document.querySelector("#sensor-frame");
const sensorVisual = document.querySelector("#sensor-visual");
const statusTitle = document.querySelector("#status-title");
const statusLabel = document.querySelector("#status-label");
const previewState = document.querySelector("#preview-state");
const sensorHint = document.querySelector("#sensor-hint");
const permissionNote = document.querySelector("#permission-note");
const errorMessage = document.querySelector("#error-message");
const sensitivity = document.querySelector("#sensitivity");
const sensitivityValue = document.querySelector("#sensitivity-value");
const meterFill = document.querySelector("#meter-fill");
const activityMeter = document.querySelector(".activity-meter");
const activityLevel = document.querySelector("#activity-level");
const eventCount = document.querySelector("#event-count");
const eventMessage = document.querySelector("#event-message");
const eventTime = document.querySelector("#event-time");
const clock = document.querySelector("#clock");

const sensitivitySettings = {
  1: { label: "Low", threshold: 1.4 },
  2: { label: "Balanced", threshold: 0.75 },
  3: { label: "High", threshold: 0.35 },
};

let monitoring = false;
let baseline = null;
let motionCooldownUntil = 0;
let eventTotal = 0;
let sensorTimeout = null;

function updateClock() {
  clock.textContent = new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date());
}

function updateSensitivity() {
  const setting = sensitivitySettings[sensitivity.value];
  sensitivityValue.textContent = setting.label;
  const progress = ((Number(sensitivity.value) - 1) / 2) * 100;
  sensitivity.style.setProperty("--range-progress", `${progress}%`);
  sensitivity.style.background = `linear-gradient(to right, var(--green) ${progress}%, #3b4336 ${progress}%)`;
}

function setMotionLevel(level) {
  const percent = Math.min(100, Math.round(level * 22));
  meterFill.style.width = `${percent}%`;
  activityMeter.setAttribute("aria-valuenow", String(percent));
  activityLevel.textContent = level > 1.1 ? "Movement detected" : level > 0.25 ? "Small movement" : "Still";
}

function showMotion(event) {
  if (!monitoring) return;

  const acceleration = event.acceleration;
  const includingGravity = event.accelerationIncludingGravity;
  const values = acceleration && [acceleration.x, acceleration.y, acceleration.z].every(Number.isFinite)
    ? [acceleration.x, acceleration.y, acceleration.z]
    : includingGravity && [includingGravity.x, includingGravity.y, includingGravity.z].every(Number.isFinite)
      ? [includingGravity.x, includingGravity.y, includingGravity.z]
      : null;

  if (!values) return;
  if (sensorTimeout) {
    clearTimeout(sensorTimeout);
    sensorTimeout = null;
  }

  if (!baseline) {
    baseline = values;
    return;
  }

  const delta = values.map((value, axis) => value - baseline[axis]);
  const movement = Math.hypot(...delta);
  const now = Date.now();
  const { threshold } = sensitivitySettings[sensitivity.value];
  setMotionLevel(movement);

  if (movement > threshold) {
    sensorVisual.style.setProperty("--tilt-x", `${Math.max(-12, Math.min(12, delta[1] * 2))}deg`);
    sensorVisual.style.setProperty("--tilt-y", `${Math.max(-12, Math.min(12, delta[0] * -2))}deg`);
    sensorFrame.classList.add("movement-detected");
    window.clearTimeout(showMotion.indicatorTimer);
    showMotion.indicatorTimer = window.setTimeout(() => sensorFrame.classList.remove("movement-detected"), 450);

    if (now >= motionCooldownUntil) {
      eventTotal += 1;
      eventCount.textContent = String(eventTotal);
      eventMessage.textContent = "Phone movement detected";
      eventTime.textContent = new Intl.DateTimeFormat(undefined, {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      }).format(new Date());
      motionCooldownUntil = now + 1500;
    }
  } else {
    sensorVisual.style.setProperty("--tilt-x", "0deg");
    sensorVisual.style.setProperty("--tilt-y", "0deg");
    sensorFrame.classList.remove("movement-detected");
    baseline = baseline.map((value, axis) => value + (values[axis] - value) * 0.04);
  }
}

function setError(message) {
  errorMessage.textContent = message;
  errorMessage.hidden = false;
}

async function startMonitoring() {
  errorMessage.hidden = true;
  errorMessage.textContent = "";
  const motionSensor = window.DeviceMotionEvent;

  if (!window.isSecureContext) {
    setError("Motion sensors need a secure connection. Open this page over HTTPS or localhost.");
    return;
  }

  if (!motionSensor) {
    setError("This browser does not support device motion. Try opening the page in your phone's browser.");
    return;
  }

  toggleButton.disabled = true;
  buttonLabel.textContent = "Enabling sensor…";

  try {
    if (typeof motionSensor.requestPermission === "function") {
      const permission = await motionSensor.requestPermission();
      if (permission !== "granted") {
        setError("Motion sensor permission was not granted. Allow motion access in your browser settings, then try again.");
        buttonLabel.textContent = "Start monitoring";
        return;
      }
    }

    baseline = null;
    motionCooldownUntil = 0;
    window.addEventListener("devicemotion", showMotion);
    monitoring = true;
    sensorFrame.classList.add("monitoring");
    statusTitle.textContent = "Watching for movement";
    statusLabel.textContent = "MONITORING";
    previewState.textContent = "SENSOR ACTIVE";
    sensorHint.textContent = "Place your phone where you want to detect movement";
    buttonLabel.textContent = "Stop monitoring";
    toggleButton.classList.add("stop");
    toggleButton.setAttribute("aria-pressed", "true");
    toggleButton.querySelector(".button-icon").innerHTML = '<path d="M5.5 5.5h9v9h-9z" fill="currentColor"/>';
    permissionNote.textContent = "Keep this page open while monitoring. Motion is measured on your device.";
    activityLevel.textContent = "Calibrating sensor…";
    sensorTimeout = window.setTimeout(() => {
      if (!baseline) {
        stopMonitoring();
        setError("No motion sensor data received. Check that your browser supports motion sensors and has permission to use them.");
      }
    }, 5000);
  } catch (error) {
    buttonLabel.textContent = "Start monitoring";
    if (error.name === "NotAllowedError" || error.name === "SecurityError") {
      setError("Motion sensor permission was blocked. Allow access in your browser settings, then try again.");
    } else {
      setError("The motion sensor could not be started. Try reloading this page in your phone's browser.");
    }
  } finally {
    toggleButton.disabled = false;
  }
}

function stopMonitoring() {
  monitoring = false;
  window.removeEventListener("devicemotion", showMotion);
  if (sensorTimeout) {
    clearTimeout(sensorTimeout);
    sensorTimeout = null;
  }
  sensorFrame.classList.remove("monitoring", "movement-detected");
  statusTitle.textContent = "Not monitoring";
  statusLabel.textContent = "STANDBY";
  previewState.textContent = "SENSOR OFF";
  sensorHint.textContent = "Set your phone down to begin";
  buttonLabel.textContent = "Start monitoring";
  toggleButton.classList.remove("stop");
  toggleButton.setAttribute("aria-pressed", "false");
  toggleButton.querySelector(".button-icon").innerHTML = '<path d="M7 4.5v11l9-5.5-9-5.5Z" fill="currentColor"/>';
  permissionNote.textContent = "Your browser may ask permission to use the device motion sensor.";
  meterFill.style.width = "0";
  activityMeter.setAttribute("aria-valuenow", "0");
  activityLevel.textContent = "Waiting for sensor";
  sensorVisual.style.setProperty("--tilt-x", "0deg");
  sensorVisual.style.setProperty("--tilt-y", "0deg");
}

toggleButton.addEventListener("click", () => {
  if (monitoring) stopMonitoring();
  else startMonitoring();
});

sensitivity.addEventListener("input", updateSensitivity);
updateSensitivity();
updateClock();
window.setInterval(updateClock, 30_000);
