"use strict";

// Keep local development same-origin; production static pages use the Render API.
const isLocalHost = ["localhost", "127.0.0.1"].includes(window.location.hostname);
window.SOLVEX_API_BASE_URL = isLocalHost ? "" : "https://solvex-api.onrender.com";
