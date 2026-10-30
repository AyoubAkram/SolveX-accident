(function () {
  const STORAGE_KEY = "resq_dispatcher_alerts";
  const DEMO_ALERTS = [
    {
      id: "ACC-001",
      title: "Vehicle collision",
      location: "Demo location, Algiers",
      description: "Two vehicles collided at a junction. Passenger trapped and bleeding reported.",
      latitude: 36.7525,
      longitude: 3.042,
      severity: "critical",
      status: "pending",
      victims: 2,
      timestamp: "2026-10-30T09:30:00",
      source: "Phone detector (demo)",
      demo: true
    },
    {
      id: "ACC-002",
      title: "Motorcycle crash",
      location: "Demo location, Oran",
      description: "Motorcyclist struck a pedestrian crossing. Patient conscious but injured.",
      latitude: 35.6995,
      longitude: -0.6412,
      severity: "high",
      status: "confirmed",
      victims: 1,
      timestamp: "2026-10-30T09:42:00",
      source: "Mobile app (demo)",
      demo: true
    },
    {
      id: "ACC-003",
      title: "Roadside impact",
      location: "Demo location, Constantine",
      description: "Single vehicle impact near the roadside barrier. Minimal injuries reported.",
      latitude: 36.365,
      longitude: 6.6147,
      severity: "medium",
      status: "dispatched",
      victims: 1,
      timestamp: "2026-10-30T10:05:00",
      source: "Witness report (demo)",
      demo: true
    },
    {
      id: "ACC-004",
      title: "Resolved traffic incident",
      location: "Demo location, Sétif",
      description: "Minor collision resolved after first aid and traffic management.",
      latitude: 36.1901,
      longitude: 5.4137,
      severity: "low",
      status: "resolved",
      victims: 1,
      timestamp: "2026-10-30T10:20:00",
      source: "Dispatch desk (demo)",
      demo: true
    }
  ];

  const HOSPITALS = [
    {
      id: "h1",
      name: "Kigali University Hospital",
      location: "Kigali, Nyarugenge",
      lat: -1.9498,
      lng: 30.0569,
      phone: "Demo only - not verified",
      capabilities: ["Trauma", "Emergency", "Surgery"]
    },
    {
      id: "h2",
      name: "Rwanda Military Hospital",
      location: "Kigali, Nyarugenge",
      lat: -1.9444,
      lng: 30.0741,
      phone: "Demo only - not verified",
      capabilities: ["Critical care", "Trauma"]
    },
    {
      id: "h3",
      name: "Muhima District Hospital",
      location: "Kigali, Muhima",
      lat: -1.9573,
      lng: 30.0918,
      phone: "Demo only - not verified",
      capabilities: ["Emergency", "Maternity"]
    }
  ];

  let lastLoadMeta = {
    source: "demo",
    error: null
  };

  function normalizeStatus(value) {
    const statusMap = {
      pending: "pending",
      confirmed: "confirmed",
      dispatched: "dispatched",
      emergency: "dispatched",
      resolved: "resolved",
      closed: "resolved",
      received: "pending",
      arrived: "confirmed",
      new: "pending",
      active: "pending",
      processing: "pending",
      in_progress: "pending"
    };
    return statusMap[String(value || "").toLowerCase()] || "pending";
  }

  function estimateSeverityFromData(alert) {
    const impact = Number(alert?.impact_g ?? alert?.data?.impact_g ?? 0);
    const speed = Number(alert?.speed_before ?? alert?.data?.speed_before ?? 0);
    const rollover = Boolean(alert?.rollover ?? alert?.data?.rollover);
    const victims = Number(alert?.victims ?? alert?.data?.victims ?? 1);
    const bleeding = Boolean(alert?.bleeding ?? alert?.data?.bleeding);
    const conscious = alert?.conscious ?? alert?.data?.conscious;

    let score = 0;

    if (impact >= 10) score += 35;
    else if (impact >= 6) score += 20;

    if (speed >= 90) score += 25;
    else if (speed >= 60) score += 15;

    if (rollover) score += 20;
    if (victims > 2) score += 15;
    else if (victims === 2) score += 8;
    if (bleeding) score += 10;
    if (conscious === false) score += 10;

    if (score >= 70) return 'critical';
    if (score >= 40) return 'high';
    if (score >= 20) return 'medium';
    return 'low';
  }

  function normalizeSeverity(value) {
    const map = {
      critical: "critical",
      high: "high",
      serious: "high",
      medium: "medium",
      warning: "medium",
      low: "low",
      minor: "low",
      resolved: "low",
      red: "critical",
      orange: "high",
      green: "low",
      severity_low: "low",
      severity_medium: "medium",
      severity_high: "high",
      severity_critical: "critical"
    };
    return map[String(value || "").toLowerCase()] || "medium";
  }

  function toDisplayTime(dateLike) {
    const date = new Date(dateLike || Date.now());
    return Number.isNaN(date.getTime()) ? "--:--" : date.toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit"
    });
  }

  function normalizeAlert(alert) {
    const safe = alert || {};
    const lat = Number(safe.latitude ?? safe.lat ?? safe.data?.latitude ?? safe.data?.lat ?? 0);
    const lng = Number(safe.longitude ?? safe.lng ?? safe.data?.longitude ?? safe.data?.lng ?? 0);
    const normalized = {
      id: safe.id || `ACC-${Math.floor(Math.random() * 9000 + 1000)}`,
      title: safe.title || "Emergency alert",
      location: safe.location || "Unknown location",
      description: safe.description || "No description provided.",
      lat,
      lng,
      severity: normalizeSeverity(
        safe.severity ??
        safe.level ??
        safe.analysis?.severity?.level ??
        safe.severity_level ??
        estimateSeverityFromData(safe)
      ),
      status: normalizeStatus(safe.status ?? safe.state ?? safe.alert_status),
      victims: Number(safe.victims ?? safe.data?.victims ?? 1),
      timestamp: safe.timestamp || safe.received_at || new Date().toISOString(),
      gps: safe.gps || `${lat.toFixed(4)}, ${lng.toFixed(4)}`,
      source: safe.source || "Dispatch desk",
      demo: !!safe.demo,
      backendCompatible: !!safe.backendCompatible,
      hospitals: Array.isArray(safe.hospitals) ? safe.hospitals : []
    };

    return normalized;
  }

  function readLocalAlerts() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(DEMO_ALERTS));
        return DEMO_ALERTS.map(normalizeAlert);
      }
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) && parsed.length ? parsed.map(normalizeAlert) : DEMO_ALERTS.map(normalizeAlert);
    } catch (error) {
      return DEMO_ALERTS.map(normalizeAlert);
    }
  }

  function saveLocalAlerts(alerts) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(alerts));
  }

  function getDistanceKm(lat1, lng1, lat2, lng2) {
    const toRad = (value) => (value * Math.PI) / 180;
    const earthRadius = 6371;
    const dLat = toRad(lat2 - lat1);
    const dLng = toRad(lng2 - lng1);
    const a =
      Math.sin(dLat / 2) * Math.sin(dLat / 2) +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) *
      Math.sin(dLng / 2) * Math.sin(dLng / 2);
    return earthRadius * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }

  function getSuggestedHospitalsForAlert(alert) {
    const targetLat = Number(alert.lat || 0);
    const targetLng = Number(alert.lng || 0);
    const list = HOSPITALS.map((hospital) => ({
      ...hospital,
      distanceKm: getDistanceKm(targetLat, targetLng, hospital.lat, hospital.lng),
      etaMin: Math.max(4, Math.round(getDistanceKm(targetLat, targetLng, hospital.lat, hospital.lng) * 3))
    })).sort((a, b) => a.distanceKm - b.distanceKm);

    return list;
  }

  function computeStats(alerts) {
    const total = alerts.length;
    const pending = alerts.filter((alert) => alert.status === "pending").length;
    const critical = alerts.filter((alert) => alert.severity === "critical").length;
    const confirmed = alerts.filter((alert) => alert.status === "confirmed").length;
    const dispatched = alerts.filter((alert) => alert.status === "dispatched").length;
    const resolved = alerts.filter((alert) => alert.status === "resolved").length;

    return { total, pending, critical, confirmed, dispatched, resolved };
  }

  function getLastLoadMeta() {
    return { ...lastLoadMeta };
  }

  function toAlertList(payload) {
    const source = Array.isArray(payload) ? payload : payload?.alerts || payload?.results || [];
    return Array.isArray(source) ? source.map(normalizeAlert) : [];
  }

  async function loadAlerts() {
    try {
      const response = await fetch("/alerts");
      if (!response.ok) {
        throw new Error("Backend response was not successful.");
      }

      const data = await response.json();
      const normalized = toAlertList(data);

      if (!normalized.length) {
        throw new Error("No alerts were returned from the API.");
      }

      saveLocalAlerts(normalized);
      lastLoadMeta = { source: "api", error: null };
      return normalized;
    } catch (error) {
      const fallback = readLocalAlerts();
      lastLoadMeta = {
        source: "demo",
        error: error?.message || "Live API unavailable. Showing demo data instead."
      };
      return fallback;
    }
  }

  async function updateAlertStatus(alertId, nextStatus) {
    const alerts = readLocalAlerts();
    const index = alerts.findIndex((alert) => alert.id === alertId);
    if (index === -1) return null;

    const updated = { ...alerts[index], status: normalizeStatus(nextStatus) };
    alerts[index] = updated;
    saveLocalAlerts(alerts);

    try {
      const response = await fetch(`/alerts/${encodeURIComponent(alertId)}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json"
        },
        body: JSON.stringify({ status: nextStatus })
      });
      if (!response.ok) {
        return updated;
      }
      return updated;
    } catch (error) {
      return updated;
    }
  }

  window.RESQService = {
    STORAGE_KEY,
    DEMO_ALERTS,
    HOSPITALS,
    normalizeAlert,
    normalizeStatus,
    normalizeSeverity,
    estimateSeverityFromData,
    readLocalAlerts,
    saveLocalAlerts,
    getSuggestedHospitalsForAlert,
    computeStats,
    loadAlerts,
    updateAlertStatus,
    toDisplayTime,
    getLastLoadMeta,
    toAlertList
  };
})();
