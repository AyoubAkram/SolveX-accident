"use strict";

// Local pages may be hosted separately from the API during development.
const isLocalHost = ["localhost", "127.0.0.1"].includes(window.location.hostname);
window.SOLVEX_API_BASE_URL = isLocalHost
  ? `${window.location.protocol}//${window.location.hostname}:8000`
  : "https://solvex-api.onrender.com";
