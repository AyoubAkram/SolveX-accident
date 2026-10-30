"use strict";

(() => {
  const credentials = new Map();
  const encoder = new TextEncoder();
  const storageKey = (role) => `solvex.credentials.${role}`;

  function isValidCredentials(value) {
    try {
      return (
        value &&
        typeof value.keyId === "string" &&
        /^[A-Za-z0-9._-]{1,64}$/.test(value.keyId) &&
        typeof value.secret === "string" &&
        hexBytes(value.secret).length >= 32
      );
    } catch {
      return false;
    }
  }

  function hexBytes(hex) {
    if (!/^(?:[0-9a-f]{2})+$/i.test(hex)) throw new Error("The key must be hexadecimal.");
    return Uint8Array.from(hex.match(/.{2}/g), (part) => parseInt(part, 16));
  }

  function toHex(bytes) {
    return Array.from(new Uint8Array(bytes), (value) => value.toString(16).padStart(2, "0")).join("");
  }

  function randomNonce() {
    const bytes = crypto.getRandomValues(new Uint8Array(18));
    return btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
  }

  function newIdempotencyKey() {
    return Array.from(crypto.getRandomValues(new Uint8Array(18)), (value) => value.toString(16).padStart(2, "0")).join("");
  }

  function promptCredentials(role, suggestedKeyId = "") {
    if (credentials.has(role)) return credentials.get(role);
    let stored;
    try {
      stored = localStorage.getItem(storageKey(role));
    } catch {
      alert("This browser does not allow saved credentials. Enter them again after reloading.");
    }
    if (stored) {
      try {
        const value = JSON.parse(stored);
        if (isValidCredentials(value)) {
          credentials.set(role, value);
          return value;
        }
        localStorage.removeItem(storageKey(role));
      } catch {
        localStorage.removeItem(storageKey(role));
      }
    }
    const roleLabel = role === "operator" ? "dispatcher" : role;
    const keyId = prompt(`Enter the provisioned ${roleLabel} key ID:`, suggestedKeyId);
    if (!keyId) return null;
    const secret = prompt(`Enter the ${roleLabel} HMAC secret (hex). It will be saved in this browser:`);
    if (!secret) return null;
    const value = { keyId, secret };
    if (!isValidCredentials(value)) {
      alert("Invalid key ID or secret. The key ID must use letters, numbers, '.', '_', ':' or '-'; the secret must be at least 64 hexadecimal characters.");
      return null;
    }
    credentials.set(role, value);
    try {
      localStorage.setItem(storageKey(role), JSON.stringify(value));
    } catch {
      alert("Credentials are active for this page but could not be saved in this browser.");
    }
    return value;
  }

  async function signedHeaders(role, method, path, body, idempotencyKey = "") {
    const value = promptCredentials(role);
    if (!value) return null;
    const timestamp = String(Math.floor(Date.now() / 1000));
    const nonce = randomNonce();
    const bodyHash = toHex(await crypto.subtle.digest("SHA-256", encoder.encode(body)));
    const canonical = [method.toUpperCase(), path, timestamp, nonce, idempotencyKey, bodyHash].join("\n");
    const key = await crypto.subtle.importKey(
      "raw",
      hexBytes(value.secret),
      { name: "HMAC", hash: "SHA-256" },
      false,
      ["sign"],
    );
    const signature = toHex(await crypto.subtle.sign("HMAC", key, encoder.encode(canonical)));
    return {
      "X-SolveX-Key-Id": value.keyId,
      "X-SolveX-Timestamp": timestamp,
      "X-SolveX-Nonce": nonce,
      "X-SolveX-Signature": signature,
    };
  }

  async function signedFetch(path, options = {}, role, idempotencyKey = "") {
    const method = (options.method || "GET").toUpperCase();
    const body = options.body || "";
    const url = new URL(path, location.href);
    const headers = { ...(options.headers || {}) };
    if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
    const auth = await signedHeaders(role, method, url.pathname + url.search, body, idempotencyKey);
    if (!auth) return null;
    Object.assign(headers, auth);
    return fetch(url.href, { ...options, method, headers });
  }

  async function websocketAuth(role) {
    const auth = await signedHeaders(role, "GET", "/ws", "", "");
    if (!auth) return null;
    return {
      key_id: auth["X-SolveX-Key-Id"],
      timestamp: auth["X-SolveX-Timestamp"],
      nonce: auth["X-SolveX-Nonce"],
      signature: auth["X-SolveX-Signature"],
    };
  }

  window.SolveXAuth = {
    clear(role) {
      credentials.delete(role);
      try {
        localStorage.removeItem(storageKey(role));
      } catch {
        alert("Could not remove the saved credentials from this browser.");
      }
    },
    newIdempotencyKey,
    promptCredentials,
    signedFetch,
    websocketAuth,
  };
})();
