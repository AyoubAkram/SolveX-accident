/**
 * nearestHospital.js
 * Accident Detector - Victim Interface
 *
 * Uses Dijkstra's algorithm to rank hospitals, then sends the alert SMS to
 * the nearest eligible hospital first. With no road data, direct Haversine
 * links provide an estimated straight-line distance instead.
 *
 * Victim page API:
 *   window.SolveXNearestHospital.handleAccident(accident, sendSms, options);
 */

/* ------------------------------------------------------------------ */
/* 1. Helpers                                                          */
/* ------------------------------------------------------------------ */

// Straight-line distance in km between two GPS points (Haversine)
function haversineKm(a, b) {
  const R = 6371;
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(b.lat - a.lat);
  const dLng = toRad(b.lng - a.lng);
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

// Minimal binary min-heap used as Dijkstra's priority queue
class MinHeap {
  constructor() {
    this.items = [];
  }
  get size() {
    return this.items.length;
  }
  push(node, priority) {
    this.items.push({ node, priority });
    let i = this.items.length - 1;
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (this.items[parent].priority <= this.items[i].priority) break;
      [this.items[parent], this.items[i]] = [this.items[i], this.items[parent]];
      i = parent;
    }
  }
  pop() {
    const top = this.items[0];
    const last = this.items.pop();
    if (this.items.length > 0) {
      this.items[0] = last;
      let i = 0;
      const n = this.items.length;
      while (true) {
        let smallest = i;
        const l = 2 * i + 1;
        const r = 2 * i + 2;
        if (l < n && this.items[l].priority < this.items[smallest].priority) smallest = l;
        if (r < n && this.items[r].priority < this.items[smallest].priority) smallest = r;
        if (smallest === i) break;
        [this.items[smallest], this.items[i]] = [this.items[i], this.items[smallest]];
        i = smallest;
      }
    }
    return top;
  }
}

/* ------------------------------------------------------------------ */
/* 2. Road network                                                     */
/* ------------------------------------------------------------------ */

/**
 * Build a graph from road data.
 * nodes: [{ id, lat, lng }]            (intersections / road points)
 * roads: [{ from, to, km? }]           (two-way roads; km is optional,
 *                                       computed from GPS if missing)
 */
function buildGraph(nodes, roads) {
  const coords = new Map();
  const adjacency = new Map();

  for (const n of nodes) {
    coords.set(n.id, { lat: n.lat, lng: n.lng });
    adjacency.set(n.id, []);
  }

  for (const r of roads) {
    const a = coords.get(r.from);
    const b = coords.get(r.to);
    if (!a || !b) throw new Error(`Road references unknown node: ${r.from} -> ${r.to}`);
    const w = r.km ?? haversineKm(a, b);
    adjacency.get(r.from).push({ to: r.to, w });
    adjacency.get(r.to).push({ to: r.from, w }); // two-way
  }

  return { coords, adjacency };
}

// Snap a GPS position to the closest node of the graph
function nearestNode(graph, point) {
  let best = null;
  let bestDist = Infinity;
  for (const [id, c] of graph.coords) {
    const d = haversineKm(point, c);
    if (d < bestDist) {
      bestDist = d;
      best = id;
    }
  }
  return { id: best, km: bestDist };
}

/* ------------------------------------------------------------------ */
/* 3. Dijkstra                                                         */
/* ------------------------------------------------------------------ */

/**
 * Classic Dijkstra from a source node.
 * Returns { dist: Map<node, km>, prev: Map<node, node> }
 */
function dijkstra(graph, source) {
  const dist = new Map();
  const prev = new Map();
  for (const id of graph.adjacency.keys()) dist.set(id, Infinity);
  dist.set(source, 0);

  const heap = new MinHeap();
  heap.push(source, 0);

  while (heap.size > 0) {
    const { node: u, priority: d } = heap.pop();
    if (d > dist.get(u)) continue; // outdated queue entry

    for (const { to: v, w } of graph.adjacency.get(u)) {
      const alt = d + w;
      if (alt < dist.get(v)) {
        dist.set(v, alt);
        prev.set(v, u);
        heap.push(v, alt);
      }
    }
  }
  return { dist, prev };
}

function buildPath(prev, source, target) {
  const path = [target];
  let cur = target;
  while (cur !== source) {
    cur = prev.get(cur);
    if (cur === undefined) return null; // unreachable
    path.unshift(cur);
  }
  return path;
}

/* ------------------------------------------------------------------ */
/* 4. Find hospitals sorted by graph distance                           */
/* ------------------------------------------------------------------ */

/**
 * hospitals: [{ name, phone, nodeId }] (nodeId = graph node at the hospital)
 * Returns hospitals sorted nearest -> farthest by graph distance.
 */
function rankHospitals(graph, accident, hospitals) {
  const start = nearestNode(graph, accident);
  const { dist, prev } = dijkstra(graph, start.id);

  return hospitals
    .map((h) => ({
      ...h,
      roadKm: dist.get(h.nodeId) + start.km, // include the gap accident -> road
      path: buildPath(prev, start.id, h.nodeId),
    }))
    .filter((h) => Number.isFinite(h.roadKm)) // drop unreachable hospitals
    .sort((a, b) => a.roadKm - b.roadKm);
}

/* ------------------------------------------------------------------ */
/* 5. Send the SMS (nearest first, fallback to the next ones)          */
/* ------------------------------------------------------------------ */

/**
 * sendSms(phone, message, hospital) must return a Promise that resolves
 * on success and rejects on failure. The provider stays server-side.
 */
async function alertNearestHospital(graph, accident, hospitals, sendSms) {
  const ranked = rankHospitals(graph, accident, hospitals);
  if (ranked.length === 0) throw new Error("No reachable hospital found.");

  const mapsLink = `https://www.google.com/maps?q=${accident.lat},${accident.lng}`;
  const attempts = [];

  for (const hospital of ranked) {
    const message =
      `ACCIDENT ALERT: a crash was detected. ` +
      `Location: ${mapsLink} ` +
      `(approx. ${hospital.roadKm.toFixed(1)} km from ${hospital.name}). ` +
      `Please send an ambulance.`;

    try {
      await sendSms(hospital.phone, message);
      attempts.push({ hospital: hospital.name, ok: true });
      return { notified: hospital, attempts, ranked };
    } catch (err) {
      attempts.push({ hospital: hospital.name, ok: false, error: String(err) });
      // try the next nearest hospital
    }
  }
  throw new Error("SMS failed for all hospitals: " + JSON.stringify(attempts));
}

/* ------------------------------------------------------------------ */
/* 6. Database hospitals and fallback graph                            */
/* ------------------------------------------------------------------ */

const SMS_COOLDOWN_MS = 60_000;
const handledAlerts = new Map();
const E164_PHONE = /^\+[1-9]\d{7,14}$/;

async function loadHospitalData(apiUrl, includeUnverified = false) {
  const response = await fetch(apiUrl("/hospitals"));
  if (!response.ok) throw new Error("Hospital list request failed (" + response.status + ").");
  const rows = await response.json();
  if (!Array.isArray(rows)) throw new Error("Hospital list response was invalid.");

  const hospitals = rows
    .map((row, index) => ({
      name: String(row.name || "").trim(),
      phone: String(row.phone || "").trim(),
      nodeId: "hospital-" + index,
      lat: Number(row.lat),
      lng: Number(row.lng),
      verification_status: row.verification_status,
      availability_status: row.availability_status || "unknown",
    }))
    .filter((hospital) => hospital.name && Number.isFinite(hospital.lat) && Number.isFinite(hospital.lng))
    .filter((hospital) => includeUnverified || (
      hospital.verification_status === "verified" &&
      ["available", "limited"].includes(hospital.availability_status) &&
      E164_PHONE.test(hospital.phone)
    ));

  return hospitals;
}

function directLinkGraph(accident, hospitals) {
  const nodes = [{ id: "accident", lat: accident.lat, lng: accident.lng }];
  const roads = [];
  for (const hospital of hospitals) {
    nodes.push({ id: hospital.nodeId, lat: hospital.lat, lng: hospital.lng });
    roads.push({
      from: "accident",
      to: hospital.nodeId,
      km: haversineKm(accident, hospital),
    });
  }
  return buildGraph(nodes, roads);
}

/* ------------------------------------------------------------------ */
/* 7. Entry point called after the alert is stored                      */
/* ------------------------------------------------------------------ */

async function handleAccident(accident, sendSms, options) {
  if (!accident || !Number.isFinite(Number(accident.lat)) || !Number.isFinite(Number(accident.lng))) {
    throw new Error("A valid accident location is required.");
  }
  if (typeof sendSms !== "function" || !options?.alertId || typeof options.apiUrl !== "function") {
    throw new Error("SMS callback, alert ID, and API URL are required.");
  }

  const now = Date.now();
  for (const [id, timestamp] of handledAlerts) {
    if (now - timestamp >= SMS_COOLDOWN_MS) handledAlerts.delete(id);
  }
  if (now - (handledAlerts.get(options.alertId) || 0) < SMS_COOLDOWN_MS) {
    return { skipped: true, reason: "duplicate alert within cooldown" };
  }
  handledAlerts.set(options.alertId, now);

  const hospitals = await loadHospitalData(options.apiUrl);
  if (!hospitals.length) throw new Error("No verified hospitals with valid phone numbers are configured.");
  const graph = directLinkGraph(accident, hospitals);
  const result = await alertNearestHospital(graph, accident, hospitals, sendSms);
  console.info(
    `Hospital SMS accepted for ${result.notified.name} (${result.notified.roadKm.toFixed(2)} km estimated straight-line distance).`
  );
  return result;
}

/* Manual test helper: ranks database hospitals only; it never sends SMS. */
async function testNearestHospitalRoute(apiUrl, accident = { lat: 36.7538, lng: 3.0588 }) {
  const hospitals = await loadHospitalData(apiUrl, true);
  if (!hospitals.length) return [];
  const ranked = rankHospitals(directLinkGraph(accident, hospitals), accident, hospitals);
  console.info("SMS-free hospital route test:", ranked.map(({ name, roadKm }) => ({ name, distance_km: roadKm })));
  return ranked;
}

window.SolveXNearestHospital = {
  haversineKm,
  buildGraph,
  nearestNode,
  dijkstra,
  rankHospitals,
  alertNearestHospital,
  handleAccident,
  testNearestHospitalRoute,
};
