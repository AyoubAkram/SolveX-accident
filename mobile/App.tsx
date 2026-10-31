import { StatusBar } from "expo-status-bar";
import * as Location from "expo-location";
import { DeviceMotion } from "expo-sensors";
import { activateKeepAwakeAsync, deactivateKeepAwake } from "expo-keep-awake";
import { setAudioModeAsync, useAudioPlayer } from "expo-audio";
import { useEffect, useRef, useState } from "react";
import {
  Alert,
  ActivityIndicator,
  KeyboardAvoidingView,
  Linking,
  Platform,
  Pressable,
  SafeAreaView,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";

type CrashEvent = {
  source: "sensor" | "simulated";
  lat: number;
  lng: number;
  accuracy: number | null;
  impact_g: number;
  rollover: boolean | null;
  speed_before: number | null;
  speed_after: number | null;
  detection_confidence: number;
  detection_reason: string;
};

type AlertResponse = {
  id: string;
  status: string;
  analysis?: {
    severity?: { level?: string; score?: number };
    hospitals?: HospitalRecommendation[];
  };
};

type HospitalRecord = {
  name: string;
  lat: number;
  lng: number;
  availability_status: string;
  verification_status: string;
};

type HospitalRecommendation = {
  name: string;
  distance_km: number;
  availability_status: string;
  verification_status: string;
};

type AuthResponse = {
  token: string;
  user: {
    id: string;
    username: string;
    full_name: string;
    blood_type?: BloodType | null;
    emergency_contacts?: { name: string; phone: string; relation: string }[];
  };
};

type BloodType = "A+" | "A-" | "B+" | "B-" | "AB+" | "AB-" | "O+" | "O-" | "unknown";
type SpeedSample = { timestamp: number; speedKmh: number };
type ImpactSample = { timestamp: number; impactG: number };

const BLOOD_TYPES: BloodType[] = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-", "unknown"];
const API_BASE_URL = (process.env.EXPO_PUBLIC_API_BASE_URL || "").trim().replace(/\/+$/, "");
const COUNTDOWN_SECONDS = 15;
const MIN_IMPACT_THRESHOLD = 0.5;
const INITIAL_IMPACT_THRESHOLD = 0.5;
const SEVERE_IMPACT_THRESHOLD = 3;
const MIN_SPEED_KMH = 5;
const MIN_SPEED_DROP_KMH = 5;
const API_REQUEST_TIMEOUT_MS = 12000;
const HOSPITAL_NOTIFICATION_TIMEOUT_MS = 60000;

const colors = {
  background: "#f4f6f9",
  card: "#ffffff",
  border: "#e5e9ef",
  text: "#172033",
  muted: "#6c788b",
  red: "#e6323e",
  green: "#138a68",
  orange: "#c87812",
  blue: "#3267d6",
};

function vectorMagnitude(value: { x: number | null; y: number | null; z: number | null } | null) {
  if (!value || value.x === null || value.y === null || value.z === null) return null;
  return Math.hypot(value.x, value.y, value.z);
}

function makeIdempotencyKey() {
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function haversineKm(from: { lat: number; lng: number }, to: { lat: number; lng: number }) {
  const earthRadiusKm = 6371;
  const toRadians = (degrees: number) => degrees * Math.PI / 180;
  const latitudeDelta = toRadians(to.lat - from.lat);
  const longitudeDelta = toRadians(to.lng - from.lng);
  const haversine = Math.sin(latitudeDelta / 2) ** 2
    + Math.cos(toRadians(from.lat))
      * Math.cos(toRadians(to.lat))
      * Math.sin(longitudeDelta / 2) ** 2;
  return 2 * earthRadiusKm * Math.asin(Math.sqrt(haversine));
}

function ActionButton({
  label,
  onPress,
  variant = "primary",
  disabled = false,
}: {
  label: string;
  onPress: () => void;
  variant?: "primary" | "secondary" | "danger";
  disabled?: boolean;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      disabled={disabled}
      onPress={onPress}
      style={({ pressed }) => [
        styles.button,
        variant === "secondary" && styles.secondaryButton,
        variant === "danger" && styles.dangerButton,
        disabled && styles.disabledButton,
        pressed && !disabled && styles.pressedButton,
      ]}
    >
      <Text style={[styles.buttonText, variant === "secondary" && styles.secondaryButtonText]}>
        {label}
      </Text>
    </Pressable>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <View style={styles.metric}>
      <Text style={styles.metricLabel}>{label}</Text>
      <Text style={styles.metricValue}>{value}</Text>
    </View>
  );
}

export default function App() {
  const [authMode, setAuthMode] = useState<"login" | "signup">("login");
  const [authToken, setAuthToken] = useState<string | null>(null);
  const [authUser, setAuthUser] = useState<AuthResponse["user"] | null>(null);
  const [authName, setAuthName] = useState("");
  const [authUsername, setAuthUsername] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authAge, setAuthAge] = useState("");
  const [authBloodType, setAuthBloodType] = useState<BloodType>("unknown");
  const [hasMedicalCondition, setHasMedicalCondition] = useState<boolean | null>(null);
  const [medicalCondition, setMedicalCondition] = useState("");
  const [medicalConsent, setMedicalConsent] = useState(false);
  const [emergencyContactName, setEmergencyContactName] = useState("");
  const [emergencyContactPhone, setEmergencyContactPhone] = useState("");
  const [emergencyContactRelation, setEmergencyContactRelation] = useState("");
  const [emergencyContactConsent, setEmergencyContactConsent] = useState(false);
  const [authBusy, setAuthBusy] = useState(false);
  const [authMessage, setAuthMessage] = useState("");
  const [location, setLocation] = useState<Location.LocationObject | null>(null);
  const [locationMessage, setLocationMessage] = useState("Requesting location permission...");
  const [locationBusy, setLocationBusy] = useState(false);
  const [detectionEnabled, setDetectionEnabled] = useState(false);
  const [detectorMessage, setDetectorMessage] = useState("Automatic detection off");
  const [impactNow, setImpactNow] = useState(0);
  const [peakImpact, setPeakImpact] = useState(0);
  const [eventCount, setEventCount] = useState(0);
  const [impactThreshold, setImpactThreshold] = useState(INITIAL_IMPACT_THRESHOLD);
  const [alertStage, setAlertStage] = useState<"idle" | "countdown" | "sending" | "sent" | "error">("idle");
  const [countdown, setCountdown] = useState(COUNTDOWN_SECONDS);
  const [alertMessage, setAlertMessage] = useState("");
  const [alertSoundMessage, setAlertSoundMessage] = useState("");
  const [alertId, setAlertId] = useState<string | null>(null);
  const [hospitalNotificationMessage, setHospitalNotificationMessage] = useState("");
  const [hospitalSmsRetryable, setHospitalSmsRetryable] = useState(false);
  const [hospitalSmsRetryBusy, setHospitalSmsRetryBusy] = useState(false);
  const [recommendedHospitals, setRecommendedHospitals] = useState<HospitalRecommendation[]>([]);
  const [hospitalStatusMessage, setHospitalStatusMessage] = useState("Finding nearby hospitals...");
  const [hospitalsLoading, setHospitalsLoading] = useState(false);
  const [victims, setVictims] = useState(1);
  const [conscious, setConscious] = useState<boolean | null>(null);
  const [bleeding, setBleeding] = useState<boolean | null>(null);
  const [detailsMessage, setDetailsMessage] = useState("");
  const [showFollowUp, setShowFollowUp] = useState(false);
  const [showProfileEditor, setShowProfileEditor] = useState(false);
  const [profileBloodType, setProfileBloodType] = useState<BloodType>("unknown");
  const [profileMedicalConsent, setProfileMedicalConsent] = useState(false);
  const [profileContactName, setProfileContactName] = useState("");
  const [profileContactPhone, setProfileContactPhone] = useState("");
  const [profileContactRelation, setProfileContactRelation] = useState("");
  const [profileContactConsent, setProfileContactConsent] = useState(false);
  const [profileBusy, setProfileBusy] = useState(false);
  const [profileMessage, setProfileMessage] = useState("");

  const locationRef = useRef<Location.LocationObject | null>(null);
  const alertSoundPlayer = useAudioPlayer(require("./assets/emergency-sos.mp3"));
  const locationSubscriptionRef = useRef<Location.LocationSubscription | null>(null);
  const motionSubscriptionRef = useRef<{ remove: () => void } | null>(null);
  const deviceIdRef = useRef(`expo-${Platform.OS}-${Date.now().toString(36)}`);
  const hospitalSmsRequestRef = useRef(false);
  const submissionRef = useRef<{
    idempotencyKey: string;
    body: Record<string, unknown>;
  } | null>(null);
  const countdownTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const confirmTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingRef = useRef<CrashEvent | null>(null);
  const alertSendingRef = useRef(false);
  const sensorCandidateRef = useRef(false);
  const lastImpactAtRef = useRef(0);
  const freeFallStartedRef = useRef<number | null>(null);
  const lastFreeFallAtRef = useRef(0);
  const speedHistoryRef = useRef<SpeedSample[]>([]);
  const impactHistoryRef = useRef<ImpactSample[]>([]);
  const lastLogRef = useRef("");

  useEffect(() => {
    return () => {
      locationSubscriptionRef.current?.remove();
      motionSubscriptionRef.current?.remove();
      if (countdownTimerRef.current) clearInterval(countdownTimerRef.current);
      if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current);
      deactivateKeepAwake();
    };
  }, []);

  useEffect(() => {
    if (alertStage !== "countdown") return;

    let active = true;
    void (async () => {
      try {
        await setAudioModeAsync({ playsInSilentMode: true });
        await alertSoundPlayer.seekTo(0);
        if (!active) return;
        alertSoundPlayer.loop = true;
        alertSoundPlayer.play();
      } catch (error) {
        if (active) {
          setAlertSoundMessage(`Alert sound unavailable: ${error instanceof Error ? error.message : String(error)}`);
        }
      }
    })();

    return () => {
      active = false;
      alertSoundPlayer.pause();
    };
  }, [alertStage, alertSoundPlayer]);

  useEffect(() => {
    if (authUser) void requestLocation();
  }, [authUser]);

  useEffect(() => {
    if (!detectionEnabled) {
      motionSubscriptionRef.current?.remove();
      motionSubscriptionRef.current = null;
      deactivateKeepAwake();
      return;
    }

    let active = true;
    void (async () => {
      try {
        const available = await DeviceMotion.isAvailableAsync();
        if (!active) return;
        if (!available) {
          setDetectorMessage("Motion sensors are unavailable on this device.");
          setDetectionEnabled(false);
          return;
        }

        DeviceMotion.setUpdateInterval(150);
        motionSubscriptionRef.current = DeviceMotion.addListener((reading) => {
          const now = Date.now();
          const gravityMagnitude = vectorMagnitude(reading.accelerationIncludingGravity);
          const accelerationMagnitude = vectorMagnitude(reading.acceleration);
          if (gravityMagnitude === null && accelerationMagnitude === null) return;

          const gravityG = gravityMagnitude === null ? null : gravityMagnitude / 9.81;
          const impactG = accelerationMagnitude === null
            ? Math.max(0, (gravityG ?? 1) - 1)
            : accelerationMagnitude / 9.81;
          setImpactNow(impactG);

          if (gravityG !== null && gravityG < 0.35) {
            if (freeFallStartedRef.current === null) freeFallStartedRef.current = now;
          } else if (freeFallStartedRef.current !== null) {
            if (now - freeFallStartedRef.current >= 80) lastFreeFallAtRef.current = now;
            freeFallStartedRef.current = null;
          }

          const impactHistory = impactHistoryRef.current;
          impactHistory.push({ timestamp: now, impactG });
          impactHistoryRef.current = impactHistory.filter((sample) => now - sample.timestamp <= 500);
          const peak = Math.max(...impactHistoryRef.current.map((sample) => sample.impactG));
          setPeakImpact((previous) => Math.max(previous, peak));

          if (impactG < impactThreshold || sensorCandidateRef.current || now - lastImpactAtRef.current < 8000) return;
          lastImpactAtRef.current = now;
          if (now - lastFreeFallAtRef.current < 1500) {
            setDetectorMessage("Impact ignored: recent free-fall detected.");
            return;
          }

          sensorCandidateRef.current = true;
          const recentSpeeds = speedHistoryRef.current
            .filter((sample) => now - sample.timestamp <= 6000)
            .map((sample) => sample.speedKmh);
          const speedBefore = recentSpeeds.length ? Math.max(...recentSpeeds) : null;
          setDetectorMessage(`Impact ${peak.toFixed(1)} g; checking for vehicle speed change...`);
          confirmTimerRef.current = setTimeout(() => {
            sensorCandidateRef.current = false;
            const currentLocation = locationRef.current;
            const speedAfter = currentLocation && Date.now() - currentLocation.timestamp <= 5000
              && currentLocation.coords.speed !== null
              ? currentLocation.coords.speed * 3.6
              : null;
            const speedDrop = speedBefore !== null && speedAfter !== null
              && speedBefore >= MIN_SPEED_KMH && speedBefore - speedAfter >= MIN_SPEED_DROP_KMH;
            const severe = peak >= SEVERE_IMPACT_THRESHOLD;
            if (!speedDrop && !severe) {
              setDetectorMessage("Impact not confirmed: no speed drop or severe impact. Keep monitoring.");
              return;
            }
            if (!currentLocation) {
              setDetectorMessage("Crash detected, but GPS location is not available.");
              return;
            }
            const reasons = [`impact ${peak.toFixed(1)} g`];
            if (speedDrop) reasons.push(`speed dropped ${Math.round(speedBefore! - speedAfter!)} km/h`);
            if (severe) reasons.push("severe impact threshold reached");
            setDetectorMessage("Crash confirmed; opening countdown.");
            startCrash({
              source: "sensor",
              lat: currentLocation.coords.latitude,
              lng: currentLocation.coords.longitude,
              accuracy: currentLocation.coords.accuracy,
              impact_g: Number(peak.toFixed(2)),
              rollover: null,
              speed_before: speedBefore,
              speed_after: speedAfter,
              detection_confidence: speedDrop ? 0.95 : 0.7,
              detection_reason: reasons.join("; "),
            });
          }, 300);
        });
        await activateKeepAwakeAsync();
        setDetectorMessage("Detection active. Keep the app open while driving.");
      } catch (error) {
        if (!active) return;
        setDetectorMessage(`Could not start motion detection: ${String(error)}`);
        setDetectionEnabled(false);
      }
    })();

    return () => {
      active = false;
      motionSubscriptionRef.current?.remove();
      motionSubscriptionRef.current = null;
      if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current);
      sensorCandidateRef.current = false;
      deactivateKeepAwake();
    };
  }, [detectionEnabled, impactThreshold]);

  useEffect(() => {
    const coords = location?.coords;
    if (!coords || coords.speed === null) return;
    const now = Date.now();
    speedHistoryRef.current.push({ timestamp: now, speedKmh: coords.speed * 3.6 });
    speedHistoryRef.current = speedHistoryRef.current.filter((sample) => now - sample.timestamp <= 15000);
  }, [location]);

  async function submitAuth() {
    if (authBusy) return;
    const username = authUsername.trim();
    if (authMode === "signup" && !authName.trim()) {
      setAuthMessage("Enter your name to create an account.");
      return;
    }
    if (authMode === "signup") {
      const age = Number(authAge);
      if (!Number.isInteger(age) || age < 1 || age > 120) {
        setAuthMessage("Enter an age between 1 and 120.");
        return;
      }
      if (hasMedicalCondition === null) {
        setAuthMessage("Please tell us whether you have a medical condition.");
        return;
      }
      if (hasMedicalCondition && !medicalCondition.trim()) {
        setAuthMessage("Add your medical condition, or select No.");
        return;
      }
      if (emergencyContactConsent) {
        if (!emergencyContactName.trim()) {
          setAuthMessage("Enter your emergency contact's name.");
          return;
        }
        if (emergencyContactPhone.trim().length < 5) {
          setAuthMessage("Enter a valid emergency contact phone number.");
          return;
        }
        if (!emergencyContactRelation.trim()) {
          setAuthMessage("Enter how your emergency contact is related to you.");
          return;
        }
      }
      if (
        !emergencyContactConsent
        && (emergencyContactName.trim() || emergencyContactPhone.trim() || emergencyContactRelation.trim())
      ) {
        setAuthMessage("To show the emergency contact on your responder ID, check the contact-sharing consent box.");
        return;
      }
      if (!medicalConsent && authBloodType !== "unknown") {
        setAuthMessage("To save your blood type for the responder ID, check the health-details consent box.");
        return;
      }
    }
    if (username.length < 3 || username.length > 40) {
      setAuthMessage("Choose a username between 3 and 40 characters.");
      return;
    }
    if (!authPassword) {
      setAuthMessage("Enter your password.");
      return;
    }
    if (authMode === "signup" && authPassword.length < 10) {
      setAuthMessage("Your password must be at least 10 characters.");
      return;
    }
    if (!API_BASE_URL) {
      setAuthMessage("Set the API address in mobile/.env and restart Expo before signing in.");
      return;
    }
    setAuthBusy(true);
    setAuthMessage("");
    const controller = new AbortController();
    let requestTimedOut = false;
    try {
      const endpoint = authMode === "signup" ? "/auth/signup" : "/auth/login";
      const payload = authMode === "signup"
        ? {
          username: username.toLowerCase(),
          full_name: authName.trim(),
          password: authPassword,
          medical_consent: medicalConsent,
          ...(medicalConsent
            ? {
              age: Number(authAge),
              blood_type: authBloodType,
              has_medical_condition: hasMedicalCondition,
              medical_condition: hasMedicalCondition ? medicalCondition.trim() : null,
            }
            : {}),
          emergency_contact_consent: emergencyContactConsent,
          ...(emergencyContactConsent
            ? {
              emergency_contact_name: emergencyContactName.trim(),
              emergency_contact_phone: emergencyContactPhone.trim(),
              emergency_contact_relation: emergencyContactRelation.trim(),
            }
            : {}),
        }
        : { username, password: authPassword };
      const timeout = setTimeout(() => {
        requestTimedOut = true;
        controller.abort();
      }, API_REQUEST_TIMEOUT_MS);
      let response: Response;
      try {
        response = await fetch(`${API_BASE_URL}${endpoint}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
          signal: controller.signal,
        });
      } finally {
        clearTimeout(timeout);
      }
      const result = await response.json().catch(() => ({})) as AuthResponse & {
        detail?: { message?: string } | string;
      };
      if (!response.ok) {
        const detail = typeof result.detail === "string"
          ? result.detail
          : result.detail?.message;
        throw new Error(detail || `API returned ${response.status}`);
      }
      if (!result.token || !result.user) {
        throw new Error("The API returned an incomplete account response.");
      }
      setAuthToken(result.token);
      setAuthUser(result.user);
      setAuthPassword("");
      setAuthMessage("");
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error);
      if (requestTimedOut || controller.signal.aborted || (error instanceof Error && error.name === "AbortError")) {
        setAuthMessage("The server took too long to respond. Check that the API is running and try again.");
      } else if (/fetch|network|cancel/i.test(errorMessage)) {
        setAuthMessage(
          `Couldn't reach the API at ${API_BASE_URL}. Connect your phone and computer to the same Wi-Fi, restart the API, and try again.`,
        );
      } else {
        setAuthMessage(errorMessage);
      }
    } finally {
      setAuthBusy(false);
    }
  }

  async function signOut() {
    if (!authToken) return;
    try {
      const response = await fetch(`${API_BASE_URL}/auth/logout`, {
        method: "POST",
        headers: { Authorization: `Bearer ${authToken}` },
      });
      if (!response.ok) throw new Error(`API returned ${response.status}`);
      if (detectionEnabled) setDetectionEnabled(false);
      cancelCountdown();
      resetAlert();
      locationSubscriptionRef.current?.remove();
      locationSubscriptionRef.current = null;
      locationRef.current = null;
      setLocation(null);
      setAuthToken(null);
      setAuthUser(null);
    } catch (error) {
      Alert.alert("Couldn't sign out", error instanceof Error ? error.message : String(error));
    }
  }

  async function requestLocation() {
    setLocationBusy(true);
    setLocationMessage("Requesting location permission...");
    try {
      const current = await Location.getForegroundPermissionsAsync();
      const permission = current.granted ? current : await Location.requestForegroundPermissionsAsync();
      if (!permission.granted) {
        setLocationMessage("Location permission is needed for alerts. Allow it in your phone settings, then tap retry.");
        setLocationBusy(false);
        return;
      }

      setLocationMessage("Finding your location...");
      locationSubscriptionRef.current?.remove();
      locationSubscriptionRef.current = await Location.watchPositionAsync(
        {
          accuracy: Location.Accuracy.BestForNavigation,
          timeInterval: 1000,
          distanceInterval: 1,
        },
        (position) => {
          locationRef.current = position;
          setLocation(position);
          setLocationMessage("");
        },
      );
      setLocationBusy(false);
    } catch (error) {
      setLocationMessage(`Could not get GPS: ${String(error)}`);
      setLocationBusy(false);
    }
  }

  function startCrash(event: CrashEvent) {
    if (pendingRef.current || alertSendingRef.current) return;
    pendingRef.current = event;
    setEventCount((count) => count + 1);
    setAlertId(null);
    setHospitalNotificationMessage("");
    setRecommendedHospitals([]);
    setHospitalStatusMessage("Finding nearby hospitals...");
    setHospitalsLoading(false);
    setAlertMessage("");
    setAlertSoundMessage("");
    submissionRef.current = null;
    setAlertStage("countdown");
    setCountdown(COUNTDOWN_SECONDS);
    if (countdownTimerRef.current) clearInterval(countdownTimerRef.current);

    let remaining = COUNTDOWN_SECONDS;
    countdownTimerRef.current = setInterval(() => {
      remaining -= 1;
      setCountdown(remaining);
      if (remaining <= 0) {
        if (countdownTimerRef.current) clearInterval(countdownTimerRef.current);
        countdownTimerRef.current = null;
        void sendAlert(event);
      }
    }, 1000);
  }

  function simulateCrash() {
    const currentLocation = locationRef.current;
    if (!currentLocation) {
      Alert.alert("Waiting for GPS", "Allow location access and wait for the GPS accuracy to appear before simulating a crash.");
      return;
    }
    startCrash({
      source: "simulated",
      lat: currentLocation.coords.latitude,
      lng: currentLocation.coords.longitude,
      accuracy: currentLocation.coords.accuracy,
      impact_g: 8.5,
      rollover: false,
      speed_before: 50,
      speed_after: 0,
      detection_confidence: 1,
      detection_reason: "Local test simulation; no real crash detected",
    });
  }

  async function sendAlert(event = pendingRef.current) {
    if (!event || alertSendingRef.current) return;
    if (!API_BASE_URL) {
      setAlertStage("error");
      setAlertMessage("Set EXPO_PUBLIC_API_BASE_URL in mobile/.env and restart Expo. On a phone, use your computer's LAN IP, not localhost.");
      return;
    }

    alertSendingRef.current = true;
    setAlertStage("sending");
    setAlertMessage("Sending alert...");
    if (!submissionRef.current) {
      submissionRef.current = {
        idempotencyKey: makeIdempotencyKey(),
        body: {
          device_id: deviceIdRef.current,
          lat: event.lat,
          lng: event.lng,
          accuracy: event.accuracy,
          timestamp: Date.now(),
          source: event.source,
          impact_g: event.impact_g,
          rollover: event.rollover,
          speed_before: event.speed_before,
          speed_after: event.speed_after,
          detection_confidence: event.detection_confidence,
          detection_reason: event.detection_reason,
          victims: 1,
        },
      };
    }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), API_REQUEST_TIMEOUT_MS);
    try {
      const response = await fetch(`${API_BASE_URL}/alerts`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": submissionRef.current.idempotencyKey,
          ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
        },
        body: JSON.stringify(submissionRef.current.body),
        signal: controller.signal,
      });

      if (!response.ok) {
        const body = await response.text();
        throw new Error(`API returned ${response.status}: ${body}`);
      }
      const result = await response.json() as AlertResponse;
      setAlertId(result.id);
      setRecommendedHospitals(result.analysis?.hospitals ?? []);
      if (event.source === "simulated") {
        setHospitalNotificationMessage("Hospital SMS is not sent for test simulations.");
      } else {
        setHospitalNotificationMessage("Sending the case and location to the nearest verified hospital by road...");
        void notifyNearestHospital(result.id);
      }
      setHospitalsLoading(true);
      setHospitalStatusMessage("Finding nearby hospitals...");
      const severity = result.analysis?.severity;
      const prefix = event.source === "simulated" ? "SIMULATION — " : "";
      setAlertStage("sent");
      setAlertMessage(`${prefix}Alert received${severity?.level ? ` · ${severity.level.toUpperCase()}${severity.score !== undefined ? ` (${severity.score}/100)` : ""}` : ""}.`);
      void loadNearbyHospitals(event);
    } catch (error) {
      const reason = controller.signal.aborted
        ? `Request timed out. Connect your phone and PC to the same Wi-Fi and check that the API is running at ${API_BASE_URL}.`
        : error instanceof Error
          ? error.message
          : String(error);
      setAlertStage("error");
      setAlertMessage(`Could not confirm alert delivery. ${reason} Retrying reuses the same request key to avoid duplicate alerts.`);
    } finally {
      clearTimeout(timeout);
      alertSendingRef.current = false;
    }
  }

  async function notifyNearestHospital(storedAlertId: string) {
    if (hospitalSmsRequestRef.current) return;
    hospitalSmsRequestRef.current = true;
    setHospitalSmsRetryBusy(true);
    setHospitalSmsRetryable(false);
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), HOSPITAL_NOTIFICATION_TIMEOUT_MS);
    try {
      const response = await fetch(`${API_BASE_URL}/api/send-sms`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ alert_id: storedAlertId }),
        signal: controller.signal,
      });
      const result = await response.json() as {
        ok?: boolean;
        skipped?: boolean;
        reason?: string;
        hospital?: string;
        distance_km?: number;
        route_type?: "road" | "straight_line_fallback";
        sms_status?: "pending" | "accepted" | "failed" | "unavailable" | "cooldown";
        sms_error?: string | null;
        detail?: string | { message?: string };
      };
      if (!response.ok) {
        const detail = typeof result.detail === "string"
          ? result.detail
          : result.detail?.message || "The hospital SMS request was rejected.";
        throw new Error(`${detail} (HTTP ${response.status}).`);
      }
      if (result.skipped) {
        setHospitalNotificationMessage(result.reason || "Hospital SMS was skipped.");
        return;
      }
      if (result.sms_status === "pending" && result.hospital) {
        setHospitalSmsRetryable(true);
        setHospitalNotificationMessage(
          `Case assigned to ${result.hospital}; the SMS backup is still processing.`,
        );
        return;
      }
      if (result.sms_status === "failed" && result.hospital) {
        setHospitalSmsRetryable(true);
        setHospitalNotificationMessage(
          `Case assigned to ${result.hospital}, but the SMS backup failed${result.sms_error ? `: ${result.sms_error}` : ""}. The dashboard alert remains available.`,
        );
        return;
      }
      if (result.sms_status === "unavailable") {
        setHospitalSmsRetryable(true);
        setHospitalNotificationMessage(
          typeof result.reason === "string"
            ? result.reason
            : "The hospital dashboard alert was assigned, but SMS is not configured for that hospital.",
        );
        return;
      }
      if (result.sms_status === "cooldown" && result.hospital) {
        setHospitalSmsRetryable(true);
        setHospitalNotificationMessage(
          `Case assigned to ${result.hospital}; an SMS backup attempt was already made recently.`,
        );
        return;
      }
      if (
        result.ok !== true
        || !result.hospital
        || typeof result.distance_km !== "number"
        || !Number.isFinite(result.distance_km)
      ) {
        throw new Error("The hospital SMS service returned an invalid response.");
      }
      const distanceType = result.route_type === "road" ? "km by road" : "km estimated straight-line";
      setHospitalNotificationMessage(
        `SMS backup accepted for ${result.hospital} (${result.distance_km.toFixed(1)} ${distanceType}). Delivery is not confirmed.`,
      );
    } catch (error) {
      const reason = controller.signal.aborted
        ? "The hospital notification request timed out."
        : error instanceof Error
          ? error.message
          : String(error);
      setHospitalNotificationMessage(`Hospital SMS could not be sent: ${reason} The alert is still active.`);
      setHospitalSmsRetryable(true);
    } finally {
      clearTimeout(timeout);
      hospitalSmsRequestRef.current = false;
      setHospitalSmsRetryBusy(false);
    }
  }

  async function loadNearbyHospitals(event: CrashEvent) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), API_REQUEST_TIMEOUT_MS);
    try {
      const response = await fetch(`${API_BASE_URL}/hospitals`, { signal: controller.signal });
      if (!response.ok) throw new Error(`Hospital list API returned ${response.status}.`);
      const rows: unknown = await response.json();
      if (!Array.isArray(rows)) throw new Error("Hospital list response was invalid.");

      const ranked = rows
        .filter((row): row is Record<string, unknown> => typeof row === "object" && row !== null)
        .map((row): HospitalRecord | null => {
          const lat = Number(row.lat);
          const lng = Number(row.lng);
          const name = typeof row.name === "string" ? row.name.trim() : "";
          if (!name || !Number.isFinite(lat) || lat < -90 || lat > 90
            || !Number.isFinite(lng) || lng < -180 || lng > 180) return null;
          return {
            name,
            lat,
            lng,
            availability_status: typeof row.availability_status === "string"
              ? row.availability_status
              : "unknown",
            verification_status: typeof row.verification_status === "string"
              ? row.verification_status
              : "unverified",
          };
        })
        .filter((hospital): hospital is HospitalRecord => hospital !== null)
        .map((hospital): HospitalRecommendation => ({
          name: hospital.name,
          distance_km: haversineKm(event, hospital),
          availability_status: hospital.availability_status,
          verification_status: hospital.verification_status,
        }))
        .sort((left, right) => left.distance_km - right.distance_km)
        .slice(0, 3);

      setRecommendedHospitals(ranked);
      setHospitalStatusMessage(
        ranked.length
          ? "Sorted by estimated straight-line distance from the crash location."
          : "No hospitals with valid locations are listed in the database.",
      );
    } catch (error) {
      setHospitalStatusMessage(
        controller.signal.aborted
          ? "Hospital search timed out. Check the API connection and try a new alert."
          : `Could not load hospital locations: ${error instanceof Error ? error.message : String(error)}`,
      );
    } finally {
      clearTimeout(timeout);
      setHospitalsLoading(false);
    }
  }

  function cancelCountdown() {
    if (countdownTimerRef.current) clearInterval(countdownTimerRef.current);
    countdownTimerRef.current = null;
    pendingRef.current = null;
    submissionRef.current = null;
    setAlertStage("idle");
    setAlertMessage("Cancelled. No alert was sent.");
  }

  function resetAlert() {
    if (alertSendingRef.current) return;
    if (countdownTimerRef.current) clearInterval(countdownTimerRef.current);
    countdownTimerRef.current = null;
    pendingRef.current = null;
    setAlertId(null);
    setHospitalNotificationMessage("");
    setRecommendedHospitals([]);
    setHospitalStatusMessage("Finding nearby hospitals...");
    setHospitalsLoading(false);
    setAlertMessage("");
    setDetailsMessage("");
    setConscious(null);
    setBleeding(null);
    setVictims(1);
    setShowFollowUp(false);
    setAlertStage("idle");
  }

  async function sendDetails() {
    if (!alertId || !API_BASE_URL) return;
    const details: { victims: number; conscious?: boolean; bleeding?: boolean } = { victims };
    if (conscious !== null) details.conscious = conscious;
    if (bleeding !== null) details.bleeding = bleeding;
    try {
      const response = await fetch(`${API_BASE_URL}/alerts/${encodeURIComponent(alertId)}/details`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
        },
        body: JSON.stringify(details),
      });
      if (!response.ok) throw new Error(`API returned ${response.status}`);
      setDetailsMessage("Details sent.");
    } catch (error) {
      setDetailsMessage(`Could not send details: ${error instanceof Error ? error.message : String(error)}`);
    }
  }

  async function callEmergencyContact(phone: string) {
    try {
      await Linking.openURL(`tel:${phone}`);
    } catch (error) {
      Alert.alert(
        "Calling unavailable",
        error instanceof Error ? error.message : "This device cannot place phone calls.",
      );
    }
  }

  function openProfileEditor() {
    if (!authUser) return;
    setProfileBloodType(authUser.blood_type || "unknown");
    setProfileMedicalConsent(Boolean(authUser.blood_type && authUser.blood_type !== "unknown"));
    setProfileContactName(emergencyContact?.name || "");
    setProfileContactPhone(emergencyContact?.phone || "");
    setProfileContactRelation(emergencyContact?.relation || "");
    setProfileContactConsent(Boolean(emergencyContact));
    setProfileMessage("");
    setShowProfileEditor(true);
  }

  async function saveResponderProfile() {
    if (profileBusy || !authToken) return;
    if (profileMedicalConsent && profileBloodType === "unknown") {
      setProfileMessage("Choose your blood type, or leave health details unchecked.");
      return;
    }
    if (profileContactConsent) {
      if (!profileContactName.trim() || !profileContactRelation.trim() || profileContactPhone.trim().length < 5) {
        setProfileMessage("Enter the contact's name, phone number, and relationship.");
        return;
      }
    } else if (profileContactName.trim() || profileContactPhone.trim() || profileContactRelation.trim()) {
      setProfileMessage("Check the contact-sharing consent box to save these details.");
      return;
    }

    setProfileBusy(true);
    setProfileMessage("");
    try {
      const response = await fetch(`${API_BASE_URL}/auth/profile`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${authToken}`,
        },
        body: JSON.stringify({
          medical_consent: profileMedicalConsent,
          ...(profileMedicalConsent ? { blood_type: profileBloodType } : {}),
          emergency_contact_consent: profileContactConsent,
          ...(profileContactConsent
            ? {
              emergency_contact_name: profileContactName.trim(),
              emergency_contact_phone: profileContactPhone.trim(),
              emergency_contact_relation: profileContactRelation.trim(),
            }
            : {}),
        }),
      });
      const result = await response.json().catch(() => ({})) as AuthResponse["user"] & {
        detail?: { message?: string } | string;
      };
      if (!response.ok) {
        const detail = typeof result.detail === "string" ? result.detail : result.detail?.message;
        throw new Error(detail || `API returned ${response.status}`);
      }
      if (!result.id || !result.full_name) {
        throw new Error("The API returned an incomplete profile.");
      }
      setAuthUser(result);
      setShowProfileEditor(false);
      setProfileMessage("Responder profile saved.");
    } catch (error) {
      setProfileMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setProfileBusy(false);
    }
  }

  const emergencyContact = authUser?.emergency_contacts?.[0];
  const accuracyMeters = location?.coords.accuracy;
  const locationAccuracy = typeof accuracyMeters === "number" ? Math.round(accuracyMeters) : null;
  const speedMetersPerSecond = location?.coords.speed;
  const speed = typeof speedMetersPerSecond !== "number"
    ? "n/a"
    : `${Math.round(speedMetersPerSecond * 3.6)} km/h`;

  return (
    <SafeAreaView style={styles.safeArea}>
      <StatusBar style="dark" />
      {!authToken || !authUser ? (
        <KeyboardAvoidingView
          style={styles.flex}
          behavior={Platform.OS === "ios" ? "padding" : undefined}
        >
          <ScrollView
            contentContainerStyle={styles.authContainer}
            keyboardShouldPersistTaps="handled"
          >
            <View style={styles.authBrandBlock}>
              <View style={styles.brandMark}><Text style={styles.brandPlus}>+</Text></View>
              <Text style={styles.authBrand}>El Salama</Text>
              <Text style={styles.authSubtitle}>Your safety companion on every journey</Text>
            </View>
            <View style={styles.authCard}>
              <Text style={styles.authTitle}>
                {authMode === "signup" ? "Create your account" : "Welcome back"}
              </Text>
              <Text style={styles.authDescription}>
                {authMode === "signup"
                  ? "Create your safety account using the existing SolveX username system."
                  : "Sign in with your SolveX username to continue."}
              </Text>
              {authMode === "signup" && (
                <>
                  <Text style={styles.inputLabel}>Full name</Text>
                  <TextInput
                    accessibilityLabel="Full name"
                    autoCapitalize="words"
                    autoComplete="name"
                    onChangeText={setAuthName}
                    placeholder="Your name"
                    placeholderTextColor="#9aa4b2"
                    style={styles.textInput}
                    value={authName}
                  />
                  <Text style={styles.inputLabel}>Age</Text>
                  <TextInput
                    accessibilityLabel="Age"
                    keyboardType="number-pad"
                    onChangeText={(value) => setAuthAge(value.replace(/[^0-9]/g, ""))}
                    placeholder="Your age"
                    placeholderTextColor="#9aa4b2"
                    style={styles.textInput}
                    value={authAge}
                  />
                  <Text style={styles.inputLabel}>Blood type</Text>
                  <View style={styles.choiceGrid}>
                    {BLOOD_TYPES.map((bloodType) => (
                      <Pressable
                        accessibilityRole="button"
                        accessibilityState={{ selected: authBloodType === bloodType }}
                        key={bloodType}
                        onPress={() => setAuthBloodType(bloodType)}
                        style={[
                          styles.choiceChip,
                          authBloodType === bloodType && styles.choiceChipSelected,
                        ]}
                      >
                        <Text
                          style={[
                            styles.choiceText,
                            authBloodType === bloodType && styles.choiceTextSelected,
                          ]}
                        >
                          {bloodType === "unknown" ? "Not sure" : bloodType}
                        </Text>
                      </Pressable>
                    ))}
                  </View>
                  <Text style={styles.inputLabel}>Do you have a medical condition?</Text>
                  <View style={styles.row}>
                    {[true, false].map((answer) => (
                      <Pressable
                        accessibilityRole="button"
                        accessibilityState={{ selected: hasMedicalCondition === answer }}
                        key={String(answer)}
                        onPress={() => {
                          setHasMedicalCondition(answer);
                          if (!answer) setMedicalCondition("");
                        }}
                        style={[
                          styles.choiceChip,
                          styles.conditionChoice,
                          hasMedicalCondition === answer && styles.choiceChipSelected,
                        ]}
                      >
                        <Text
                          style={[
                            styles.choiceText,
                            hasMedicalCondition === answer && styles.choiceTextSelected,
                          ]}
                        >
                          {answer ? "Yes" : "No"}
                        </Text>
                      </Pressable>
                    ))}
                  </View>
                  {hasMedicalCondition && (
                    <>
                      <Text style={styles.inputLabel}>Condition or illness</Text>
                      <TextInput
                        accessibilityLabel="Medical condition"
                        autoCapitalize="sentences"
                        onChangeText={setMedicalCondition}
                        placeholder="For example, asthma"
                        placeholderTextColor="#9aa4b2"
                        style={styles.textInput}
                        value={medicalCondition}
                      />
                    </>
                  )}
                  <Pressable
                    accessibilityRole="checkbox"
                    accessibilityState={{ checked: medicalConsent }}
                    onPress={() => setMedicalConsent((consented) => !consented)}
                    style={styles.consentRow}
                  >
                    <View style={[styles.checkbox, medicalConsent && styles.checkboxChecked]}>
                      {medicalConsent && <Text style={styles.checkboxCheck}>✓</Text>}
                    </View>
                    <Text style={styles.consentText}>
                      I consent to storing these health details in my SolveX profile. This is optional;
                      if unchecked, my age, blood type, and condition will not be saved.
                    </Text>
                  </Pressable>
                  <Text style={styles.inputLabel}>Emergency contact</Text>
                  <Text style={styles.note}>
                    Add someone we can call if you need help. Their name, phone number, and relationship are saved only with your permission.
                  </Text>
                  <TextInput
                    accessibilityLabel="Emergency contact name"
                    autoCapitalize="words"
                    autoComplete="name"
                    onChangeText={setEmergencyContactName}
                    placeholder="Contact's full name"
                    placeholderTextColor="#9aa4b2"
                    style={styles.textInput}
                    value={emergencyContactName}
                  />
                  <TextInput
                    accessibilityLabel="Emergency contact phone number"
                    autoComplete="tel"
                    keyboardType="phone-pad"
                    onChangeText={setEmergencyContactPhone}
                    placeholder="Phone number with country code"
                    placeholderTextColor="#9aa4b2"
                    style={styles.textInput}
                    value={emergencyContactPhone}
                  />
                  <TextInput
                    accessibilityLabel="Emergency contact relationship"
                    autoCapitalize="words"
                    onChangeText={setEmergencyContactRelation}
                    placeholder="Relationship (for example, parent)"
                    placeholderTextColor="#9aa4b2"
                    style={styles.textInput}
                    value={emergencyContactRelation}
                  />
                  <Pressable
                    accessibilityRole="checkbox"
                    accessibilityState={{ checked: emergencyContactConsent }}
                    onPress={() => setEmergencyContactConsent((consented) => !consented)}
                    style={styles.consentRow}
                  >
                    <View style={[styles.checkbox, emergencyContactConsent && styles.checkboxChecked]}>
                      {emergencyContactConsent && <Text style={styles.checkboxCheck}>✓</Text>}
                    </View>
                    <Text style={styles.consentText}>
                      I have permission to share this person's contact details with SolveX for emergency use.
                      If unchecked, the contact will not be saved.
                    </Text>
                  </Pressable>
                </>
              )}
              <Text style={styles.inputLabel}>Username</Text>
              <TextInput
                accessibilityLabel="Username"
                autoCapitalize="none"
                autoComplete="username"
                onChangeText={setAuthUsername}
                placeholder={authMode === "signup" ? "Choose a username" : "Your username"}
                placeholderTextColor="#9aa4b2"
                style={styles.textInput}
                value={authUsername}
              />
              <Text style={styles.inputLabel}>Password</Text>
              <TextInput
                accessibilityLabel="Password"
                autoCapitalize="none"
                autoComplete={authMode === "signup" ? "new-password" : "current-password"}
                onChangeText={setAuthPassword}
                onSubmitEditing={() => void submitAuth()}
                placeholder={authMode === "signup" ? "At least 10 characters" : "Your password"}
                placeholderTextColor="#9aa4b2"
                secureTextEntry
                style={styles.textInput}
                value={authPassword}
              />
              {!!authMessage && <Text accessibilityRole="alert" style={styles.errorText}>{authMessage}</Text>}
              <ActionButton
                label={authBusy
                  ? "Please wait..."
                  : authMode === "signup" ? "Create account" : "Sign in"}
                onPress={() => void submitAuth()}
                disabled={authBusy}
              />
              {authBusy && <ActivityIndicator color={colors.red} style={styles.authSpinner} />}
              <View style={styles.authSwitchRow}>
                <Text style={styles.mutedText}>
                  {authMode === "signup" ? "Already have an account?" : "New to El Salama?"}
                </Text>
                <Pressable
                  accessibilityRole="button"
                  onPress={() => {
                    setAuthMode((mode) => mode === "signup" ? "login" : "signup");
                    setAuthMessage("");
                  }}
                >
                  <Text style={styles.authSwitch}>
                    {authMode === "signup" ? " Sign in" : " Create account"}
                  </Text>
                </Pressable>
              </View>
            </View>
            <Text style={styles.footer}>
              Prototype only — not safety-certified and not for real emergency response.
            </Text>
          </ScrollView>
        </KeyboardAvoidingView>
      ) : (
        <ScrollView
          contentContainerStyle={alertStage === "sent" ? styles.idScreenContainer : styles.container}
        >
          {alertStage === "sent" ? (
            <View accessibilityLabel="Emergency identification card" style={[styles.idCard, styles.idCardFull]}>
              <View>
                <View style={styles.idCardHeader}>
                  <View>
                    <Text style={styles.idCardEyebrow}>EL SALAMA · EMERGENCY ID</Text>
                    <Text style={styles.idCardTitle}>Help me</Text>
                  </View>
                  <View style={styles.idCardBloodBadge}>
                    <Text style={styles.idCardBloodLabel}>BLOOD TYPE</Text>
                    <Text style={styles.idCardBloodValue}>
                      {authUser.blood_type && authUser.blood_type !== "unknown"
                        ? authUser.blood_type
                        : "Not saved"}
                    </Text>
                  </View>
                </View>
                <View style={styles.idCardDivider} />
                <Text style={styles.idCardLabel}>PERSON</Text>
                <Text style={styles.idCardName}>{authUser.full_name}</Text>
                <Text style={styles.idCardAlert}>{alertMessage}</Text>
                {(!authUser.blood_type || authUser.blood_type === "unknown" || !emergencyContact) && (
                  <Text style={styles.idCardMissingNote}>
                    Missing details? Add them here and choose which ones you consent to save.
                  </Text>
                )}
              </View>

              <View style={styles.idCardContact}>
                <Text style={styles.idCardLabel}>URGENT CONTACT</Text>
                {emergencyContact ? (
                  <>
                    <Text style={styles.idCardContactName}>
                      {emergencyContact.name} · {emergencyContact.relation}
                    </Text>
                    <Text style={styles.idCardPhone}>{emergencyContact.phone}</Text>
                    <Pressable
                      accessibilityRole="button"
                      onPress={() => void callEmergencyContact(emergencyContact.phone)}
                      style={styles.idCardCallButton}
                    >
                      <Text style={styles.idCardCallText}>Call emergency contact</Text>
                    </Pressable>
                  </>
                ) : (
                  <Text style={styles.idCardNoContact}>
                    No emergency contact number saved. On signup, contact details are shown only when you give consent.
                  </Text>
                )}
              </View>

              <View style={styles.idCardHospital}>
                <Text style={styles.idCardLabel}>NEAREST HOSPITAL</Text>
                <Text style={styles.idCardHospitalDistance}>{hospitalStatusMessage}</Text>
                {!!hospitalNotificationMessage && (
                  <Text style={styles.idCardHospitalDistance}>{hospitalNotificationMessage}</Text>
                )}
                {hospitalSmsRetryable && alertId && (
                  <ActionButton
                    label={hospitalSmsRetryBusy ? "Sending SMS..." : "Retry hospital SMS"}
                    onPress={() => void notifyNearestHospital(alertId)}
                    variant="secondary"
                    disabled={hospitalSmsRetryBusy}
                  />
                )}
                {hospitalsLoading && <ActivityIndicator color="#d8e5f7" style={styles.hospitalSpinner} />}
                {recommendedHospitals.length > 0 ? (
                  recommendedHospitals.map((hospital, index) => (
                    <View key={`${hospital.name}-${index}`} style={styles.idCardHospitalRow}>
                      <View style={styles.idCardHospitalDetails}>
                        <Text style={styles.idCardContactName}>{hospital.name}</Text>
                        <Text style={styles.idCardHospitalDistance}>
                          ~{hospital.distance_km.toFixed(1)} km straight-line
                        </Text>
                      </View>
                      <Text style={styles.idCardHospitalStatus}>
                        {`${hospital.verification_status === "verified" ? "Verified" : "Unverified"} · ${
                          hospital.availability_status === "unknown"
                            ? "status unknown"
                            : hospital.availability_status
                        }`}
                      </Text>
                    </View>
                  ))
                ) : (
                  <Text style={styles.idCardNoContact}>
                    {hospitalsLoading ? "" : "Ask dispatch to confirm nearby facilities before travelling."}
                  </Text>
                )}
              </View>

              <Pressable
                accessibilityRole="button"
                onPress={openProfileEditor}
                style={styles.idCardMoreButton}
              >
                <Text style={styles.idCardMoreText}>
                  {!authUser.blood_type || authUser.blood_type === "unknown" || !emergencyContact
                    ? "Add missing profile details"
                    : "Edit responder profile"}
                </Text>
              </Pressable>
              {showProfileEditor && (
                <View style={styles.idCardFollowUp}>
                  <Text style={styles.idCardFollowUpTitle}>Responder profile</Text>
                  <Text style={styles.idCardFollowUpText}>
                    Details not saved during signup can be added here. Each category is saved only with your consent.
                  </Text>
                  <Text style={styles.inputLabel}>Blood type</Text>
                  <View style={styles.choiceGrid}>
                    {BLOOD_TYPES.map((bloodType) => (
                      <Pressable
                        accessibilityRole="button"
                        accessibilityState={{ selected: profileBloodType === bloodType }}
                        key={`profile-${bloodType}`}
                        onPress={() => setProfileBloodType(bloodType)}
                        style={[
                          styles.choiceChip,
                          profileBloodType === bloodType && styles.choiceChipSelected,
                        ]}
                      >
                        <Text
                          style={[
                            styles.choiceText,
                            profileBloodType === bloodType && styles.choiceTextSelected,
                          ]}
                        >
                          {bloodType === "unknown" ? "Not sure" : bloodType}
                        </Text>
                      </Pressable>
                    ))}
                  </View>
                  <Pressable
                    accessibilityRole="checkbox"
                    accessibilityState={{ checked: profileMedicalConsent }}
                    onPress={() => setProfileMedicalConsent((consented) => !consented)}
                    style={styles.consentRow}
                  >
                    <View style={[styles.checkbox, profileMedicalConsent && styles.checkboxChecked]}>
                      {profileMedicalConsent && <Text style={styles.checkboxCheck}>✓</Text>}
                    </View>
                    <Text style={[styles.consentText, styles.idCardConsentText]}>
                      I consent to saving and showing my blood type on the responder card.
                    </Text>
                  </Pressable>
                  <Text style={styles.inputLabel}>Emergency contact</Text>
                  <TextInput
                    accessibilityLabel="Profile emergency contact name"
                    autoCapitalize="words"
                    onChangeText={setProfileContactName}
                    placeholder="Contact's full name"
                    placeholderTextColor="#9aa4b2"
                    style={styles.textInput}
                    value={profileContactName}
                  />
                  <TextInput
                    accessibilityLabel="Profile emergency contact phone"
                    keyboardType="phone-pad"
                    onChangeText={setProfileContactPhone}
                    placeholder="Phone number with country code"
                    placeholderTextColor="#9aa4b2"
                    style={styles.textInput}
                    value={profileContactPhone}
                  />
                  <TextInput
                    accessibilityLabel="Profile emergency contact relationship"
                    autoCapitalize="words"
                    onChangeText={setProfileContactRelation}
                    placeholder="Relationship (for example, parent)"
                    placeholderTextColor="#9aa4b2"
                    style={styles.textInput}
                    value={profileContactRelation}
                  />
                  <Pressable
                    accessibilityRole="checkbox"
                    accessibilityState={{ checked: profileContactConsent }}
                    onPress={() => setProfileContactConsent((consented) => !consented)}
                    style={styles.consentRow}
                  >
                    <View style={[styles.checkbox, profileContactConsent && styles.checkboxChecked]}>
                      {profileContactConsent && <Text style={styles.checkboxCheck}>✓</Text>}
                    </View>
                    <Text style={[styles.consentText, styles.idCardConsentText]}>
                      I have permission to share this person's contact details for emergency use.
                    </Text>
                  </Pressable>
                  {!!profileMessage && <Text accessibilityRole="alert" style={styles.idCardFollowUpText}>{profileMessage}</Text>}
                  <ActionButton
                    label={profileBusy ? "Saving profile..." : "Save responder profile"}
                    onPress={() => void saveResponderProfile()}
                    disabled={profileBusy}
                  />
                  <ActionButton
                    label="Cancel"
                    onPress={() => {
                      setShowProfileEditor(false);
                      setProfileMessage("");
                    }}
                    variant="secondary"
                  />
                </View>
              )}

              <View>
                <Text style={styles.idCardFooter}>Alert sent · Keep this screen visible for helpers</Text>
                <Pressable
                  accessibilityRole="button"
                  accessibilityState={{ expanded: showFollowUp }}
                  onPress={() => setShowFollowUp((visible) => !visible)}
                  style={styles.idCardMoreButton}
                >
                  <Text style={styles.idCardMoreText}>
                    {showFollowUp ? "Hide alert updates" : "Update alert details"}
                  </Text>
                </Pressable>
                {showFollowUp && (
                  <View style={styles.idCardFollowUp}>
                    <Text style={styles.idCardFollowUpTitle}>Optional follow-up</Text>
                    <Text style={styles.idCardFollowUpText}>Are you conscious and able to talk?</Text>
                    <View style={styles.row}>
                      <ActionButton label="Yes" onPress={() => setConscious(true)} variant={conscious === true ? "primary" : "secondary"} />
                      <ActionButton label="No" onPress={() => setConscious(false)} variant={conscious === false ? "primary" : "secondary"} />
                    </View>
                    <Text style={styles.idCardFollowUpText}>Heavy bleeding?</Text>
                    <View style={styles.row}>
                      <ActionButton label="Yes" onPress={() => setBleeding(true)} variant={bleeding === true ? "primary" : "secondary"} />
                      <ActionButton label="No" onPress={() => setBleeding(false)} variant={bleeding === false ? "primary" : "secondary"} />
                    </View>
                    <View style={styles.row}>
                      <ActionButton label="−" onPress={() => setVictims((count) => Math.max(1, count - 1))} variant="secondary" />
                      <Text style={[styles.victimCount, styles.idCardFollowUpText]}>People affected: {victims}</Text>
                      <ActionButton label="+" onPress={() => setVictims((count) => Math.min(50, count + 1))} variant="secondary" />
                    </View>
                    <ActionButton label="Send updated details" onPress={() => void sendDetails()} variant="secondary" />
                    {!!detailsMessage && <Text style={styles.idCardFollowUpText}>{detailsMessage}</Text>}
                  </View>
                )}
                <ActionButton label="Back to detection" onPress={resetAlert} variant="secondary" />
              </View>
            </View>
          ) : (
            <>
          <View style={styles.header}>
            <View style={styles.headerBrand}>
              <View style={styles.smallBrandMark}><Text style={styles.smallBrandPlus}>+</Text></View>
              <View>
                <Text style={styles.brand}>El Salama</Text>
                <Text style={styles.brandCaption}>CRASH PROTECTION</Text>
              </View>
            </View>
            <Text style={[styles.badge, location ? styles.badgeOk : styles.badgeWait]}>
              {locationAccuracy === null ? "GPS · WAITING" : `GPS · ±${locationAccuracy} m`}
            </Text>
          </View>

          <View style={styles.welcomeRow}>
            <View>
              <Text style={styles.eyebrow}>YOUR SAFETY DASHBOARD</Text>
              <Text style={styles.welcomeTitle}>Hello, {authUser.full_name.split(" ")[0]}</Text>
            </View>
            <Pressable accessibilityRole="button" onPress={() => void signOut()} style={styles.signOutButton}>
              <Text style={styles.signOutText}>Sign out</Text>
            </Pressable>
          </View>

          {!location && (
            <View style={styles.card}>
              <Text style={styles.cardTitle}>Location access</Text>
              <Text style={styles.bodyText}>{locationMessage || "Waiting for GPS..."}</Text>
              <ActionButton
                label={locationBusy ? "Requesting location..." : "Allow / retry location"}
                onPress={() => void requestLocation()}
                variant="secondary"
                disabled={locationBusy}
              />
            </View>
          )}

          {alertStage === "idle" && (
            <>
              <View style={[styles.card, styles.detectionCard]}>
                <View style={styles.detectionHeading}>
                  <View style={[styles.statusDot, detectionEnabled ? styles.statusDotOn : styles.statusDotOff]} />
                  <View style={styles.detectionHeadingText}>
                    <Text style={styles.cardTitle}>Crash detection</Text>
                    <Text style={styles.bodyText}>{detectorMessage}</Text>
                  </View>
                </View>
                <View style={styles.metrics}>
                  <Metric label="IMPACT NOW" value={`${impactNow.toFixed(1)} g`} />
                  <Metric label="PEAK IMPACT" value={`${peakImpact.toFixed(1)} g`} />
                  <Metric label="GPS SPEED" value={speed} />
                  <Metric label="EVENTS" value={String(eventCount)} />
                </View>
                <View style={styles.row}>
                  <ActionButton
                    label={detectionEnabled ? "Stop detection" : "Enable detection"}
                    onPress={() => {
                      if (detectionEnabled) setDetectorMessage("Automatic detection off");
                      setDetectionEnabled((enabled) => !enabled);
                    }}
                  />
                  <ActionButton
                    label="Refresh GPS"
                    onPress={() => void requestLocation()}
                    variant="secondary"
                    disabled={locationBusy}
                  />
                </View>
              </View>

              <View style={styles.card}>
                <View style={styles.cardHeadingRow}>
                  <Text style={styles.cardTitle}>Detection settings</Text>
                  <Text style={styles.thresholdPill}>{impactThreshold.toFixed(1)} g</Text>
                </View>
                <Text style={styles.bodyText}>Impact threshold</Text>
                <View style={styles.row}>
                  <ActionButton
                    label="−"
                    onPress={() => setImpactThreshold((value) => Math.max(MIN_IMPACT_THRESHOLD, Number((value - 0.5).toFixed(1))))}
                    variant="secondary"
                  />
                  <ActionButton
                    label="+"
                    onPress={() => setImpactThreshold((value) => Math.min(10, Number((value + 0.5).toFixed(1))))}
                    variant="secondary"
                  />
                </View>
                <Text style={styles.note}>
                  Impacts above this level are checked for a {MIN_SPEED_DROP_KMH} km/h speed drop or a
                  {` ${SEVERE_IMPACT_THRESHOLD} g`} severe impact before the alert countdown starts.
                  Lower thresholds can increase false alarms; this is experimental crash detection.
                </Text>
              </View>

              <View style={[styles.card, styles.testCard]}>
                <Text style={styles.cardTitle}>Test your setup</Text>
                <Text style={styles.note}>Creates a clearly marked test alert at your current GPS location.</Text>
                <ActionButton label="Simulate crash (test)" onPress={simulateCrash} variant="danger" />
              </View>
            </>
          )}

          {alertStage === "countdown" && (
            <View style={[styles.card, styles.countdownCard]}>
              <View style={styles.alertIcon}><Text style={styles.alertIconText}>!</Text></View>
              <Text style={styles.sectionTitle}>Crash detected</Text>
              <Text style={styles.countdownHint}>Sending your alert automatically in</Text>
              <Text style={styles.countdown}>{countdown}</Text>
              <Text style={styles.defaultNote}>Default details: 1 person · current GPS location</Text>
              {!!alertSoundMessage && <Text accessibilityRole="alert" style={styles.errorText}>{alertSoundMessage}</Text>}
              <ActionButton label="I'm okay — cancel alert" onPress={cancelCountdown} variant="secondary" />
              <ActionButton label="Send alert now" onPress={() => {
                if (countdownTimerRef.current) clearInterval(countdownTimerRef.current);
                countdownTimerRef.current = null;
                void sendAlert();
              }} />
            </View>
          )}

          {(alertStage === "sending" || alertStage === "error") && (
            <View style={styles.card}>
              <View style={styles.cardHeadingRow}>
                <Text style={styles.cardTitle}>
                  {alertStage === "error" ? "Alert not sent" : "Sending alert"}
                </Text>
                {alertStage === "sending" && <ActivityIndicator color={colors.red} />}
              </View>
              <Text style={styles.bodyText}>{alertMessage}</Text>
              <ActionButton label="Retry sending" onPress={() => void sendAlert()} variant="secondary" />
              <ActionButton label="Back to detection" onPress={resetAlert} variant="secondary" />
            </View>
          )}

          <Text style={styles.footer}>
            Keep the app open while monitoring. Prototype only — not an emergency service.
          </Text>
            </>
          )}
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safeArea: { flex: 1, backgroundColor: colors.background },
  flex: { flex: 1 },
  container: { flexGrow: 1, paddingHorizontal: 20, paddingTop: 14, paddingBottom: 36 },
  idScreenContainer: { flexGrow: 1, padding: 12 },
  authContainer: { flexGrow: 1, justifyContent: "center", paddingHorizontal: 24, paddingVertical: 36 },
  authBrandBlock: { alignItems: "center", marginBottom: 28 },
  brandMark: { alignItems: "center", justifyContent: "center", width: 62, height: 62, borderRadius: 31, backgroundColor: colors.red },
  brandPlus: { color: "#fff", fontSize: 42, fontWeight: "700", lineHeight: 48 },
  authBrand: { color: colors.text, fontSize: 32, fontWeight: "800", marginTop: 14 },
  authSubtitle: { color: colors.muted, fontSize: 15, marginTop: 7 },
  authCard: { backgroundColor: colors.card, borderColor: colors.border, borderWidth: 1, borderRadius: 24, padding: 22, shadowColor: "#142238", shadowOpacity: 0.06, shadowRadius: 18, shadowOffset: { width: 0, height: 8 }, elevation: 3 },
  authTitle: { color: colors.text, fontSize: 25, fontWeight: "800" },
  authDescription: { color: colors.muted, lineHeight: 21, marginTop: 7, marginBottom: 20 },
  inputLabel: { color: colors.text, fontSize: 13, fontWeight: "700", marginBottom: 7, marginTop: 10 },
  textInput: { backgroundColor: "#f8f9fb", borderColor: colors.border, borderWidth: 1, borderRadius: 12, color: colors.text, fontSize: 15, minHeight: 50, paddingHorizontal: 14 },
  choiceGrid: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 2 },
  choiceChip: { alignItems: "center", justifyContent: "center", minWidth: 58, minHeight: 40, paddingHorizontal: 12, borderRadius: 11, borderWidth: 1, borderColor: colors.border, backgroundColor: "#f8f9fb" },
  choiceChipSelected: { borderColor: colors.red, backgroundColor: "#fff0f1" },
  choiceText: { color: colors.muted, fontSize: 13, fontWeight: "700" },
  choiceTextSelected: { color: colors.red },
  conditionChoice: { flex: 1 },
  consentRow: { flexDirection: "row", alignItems: "flex-start", gap: 10, marginTop: 16 },
  checkbox: { width: 21, height: 21, alignItems: "center", justifyContent: "center", borderColor: "#cbd2dc", borderWidth: 1, borderRadius: 5, backgroundColor: "#fff", marginTop: 1 },
  checkboxChecked: { borderColor: colors.red, backgroundColor: colors.red },
  checkboxCheck: { color: "#fff", fontSize: 15, fontWeight: "800", lineHeight: 18 },
  consentText: { color: colors.muted, flex: 1, fontSize: 12, lineHeight: 18 },
  errorText: { color: colors.red, lineHeight: 20, marginTop: 12 },
  authSpinner: { marginTop: 10 },
  authSwitchRow: { flexDirection: "row", justifyContent: "center", alignItems: "center", flexWrap: "wrap", marginTop: 20 },
  mutedText: { color: colors.muted },
  authSwitch: { color: colors.red, fontWeight: "700" },
  header: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", marginBottom: 24, gap: 10 },
  headerBrand: { flexDirection: "row", alignItems: "center", gap: 10 },
  smallBrandMark: { alignItems: "center", justifyContent: "center", width: 42, height: 42, borderRadius: 21, backgroundColor: colors.red },
  smallBrandPlus: { color: "#fff", fontSize: 30, fontWeight: "700", lineHeight: 34 },
  brand: { color: colors.text, fontSize: 18, fontWeight: "800" },
  brandCaption: { color: colors.muted, fontSize: 9, fontWeight: "700", letterSpacing: 1.4, marginTop: 2 },
  badge: { borderWidth: 1, borderRadius: 20, paddingHorizontal: 10, paddingVertical: 7, overflow: "hidden", fontSize: 10, fontWeight: "700" },
  badgeOk: { color: colors.green, borderColor: "#b8e4d7", backgroundColor: "#ecf8f4" },
  badgeWait: { color: colors.orange, borderColor: "#f0d7b4", backgroundColor: "#fff8ed" },
  welcomeRow: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", marginBottom: 6 },
  eyebrow: { color: colors.muted, fontSize: 10, fontWeight: "800", letterSpacing: 1.4 },
  welcomeTitle: { color: colors.text, fontSize: 26, fontWeight: "800", marginTop: 6 },
  signOutButton: { borderColor: colors.border, borderWidth: 1, borderRadius: 10, paddingHorizontal: 12, paddingVertical: 9, backgroundColor: colors.card },
  signOutText: { color: colors.muted, fontSize: 12, fontWeight: "700" },
  card: { backgroundColor: colors.card, borderColor: colors.border, borderWidth: 1, borderRadius: 20, padding: 18, marginTop: 15, shadowColor: "#142238", shadowOpacity: 0.035, shadowRadius: 12, shadowOffset: { width: 0, height: 5 }, elevation: 1 },
  detectionCard: { borderColor: "#dce8f6" },
  detectionHeading: { flexDirection: "row", alignItems: "flex-start", gap: 12 },
  detectionHeadingText: { flex: 1 },
  statusDot: { width: 11, height: 11, borderRadius: 6, marginTop: 6 },
  statusDotOn: { backgroundColor: colors.green },
  statusDotOff: { backgroundColor: "#b2bac6" },
  cardHeadingRow: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 10 },
  cardTitle: { color: colors.text, fontSize: 17, fontWeight: "800", marginBottom: 7 },
  thresholdPill: { color: colors.red, backgroundColor: "#fff0f1", borderRadius: 12, overflow: "hidden", paddingHorizontal: 10, paddingVertical: 5, fontSize: 12, fontWeight: "800" },
  sectionTitle: { color: colors.text, fontSize: 25, fontWeight: "800", textAlign: "center" },
  bodyText: { color: colors.muted, lineHeight: 21, marginVertical: 4, flexShrink: 1, fontSize: 14 },
  note: { color: colors.muted, lineHeight: 19, marginTop: 8, fontSize: 12 },
  metrics: { flexDirection: "row", flexWrap: "wrap", gap: 9, marginTop: 15 },
  metric: { backgroundColor: "#f7f8fa", borderColor: "#edf0f4", borderWidth: 1, borderRadius: 13, padding: 12, width: "48%" },
  metricLabel: { color: colors.muted, fontSize: 9, fontWeight: "700", letterSpacing: 0.5 },
  metricValue: { color: colors.text, fontSize: 18, fontWeight: "800", marginTop: 6 },
  row: { flexDirection: "row", alignItems: "center", gap: 8, marginTop: 8 },
  button: { alignItems: "center", justifyContent: "center", backgroundColor: colors.red, borderRadius: 13, minHeight: 48, paddingHorizontal: 12, paddingVertical: 12, marginTop: 8, flex: 1 },
  secondaryButton: { backgroundColor: "#f7f8fa", borderColor: colors.border, borderWidth: 1 },
  dangerButton: { backgroundColor: colors.red },
  buttonText: { color: "#fff", fontSize: 15, fontWeight: "700", textAlign: "center" },
  secondaryButtonText: { color: colors.text, fontWeight: "700" },
  disabledButton: { opacity: 0.5 },
  pressedButton: { opacity: 0.78 },
  testCard: { backgroundColor: "#fff9f9", borderColor: "#f4d8da" },
  idCard: { backgroundColor: "#172033", borderColor: "#293852", borderWidth: 1, borderRadius: 22, padding: 21, marginTop: 15 },
  idCardFull: { flex: 1, justifyContent: "space-between", marginTop: 0, padding: 24 },
  idCardHeader: { flexDirection: "row", alignItems: "flex-start", justifyContent: "space-between", gap: 12 },
  idCardEyebrow: { color: "#b9c9e2", fontSize: 10, fontWeight: "800", letterSpacing: 1.1 },
  idCardTitle: { color: "#fff", fontSize: 27, fontWeight: "800", marginTop: 6 },
  idCardBloodBadge: { alignItems: "center", justifyContent: "center", minWidth: 86, minHeight: 70, padding: 10, borderRadius: 15, backgroundColor: "#e6323e" },
  idCardBloodLabel: { color: "#ffe2e4", fontSize: 8, fontWeight: "800", letterSpacing: 0.6 },
  idCardBloodValue: { color: "#fff", fontSize: 18, fontWeight: "900", marginTop: 4, textAlign: "center" },
  idCardDivider: { height: 1, backgroundColor: "#3a4860", marginVertical: 17 },
  idCardLabel: { color: "#b9c9e2", fontSize: 9, fontWeight: "800", letterSpacing: 1 },
  idCardName: { color: "#fff", fontSize: 23, fontWeight: "800", marginTop: 5 },
  idCardAlert: { color: "#ffd9dc", fontSize: 13, lineHeight: 19, marginTop: 8 },
  idCardMissingNote: { color: "#d8e5f7", fontSize: 12, lineHeight: 18, marginTop: 10 },
  idCardContact: { backgroundColor: "#222f43", borderRadius: 15, padding: 14, marginTop: 18 },
  idCardHospital: { backgroundColor: "#222f43", borderRadius: 15, padding: 14, marginTop: 12 },
  idCardHospitalRow: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 10, borderTopColor: "#3a4860", borderTopWidth: 1, paddingTop: 10, marginTop: 10 },
  idCardHospitalDetails: { flex: 1 },
  idCardHospitalDistance: { color: "#d8e5f7", fontSize: 13, marginTop: 4 },
  idCardHospitalStatus: { color: "#d8e5f7", fontSize: 10, fontWeight: "700", textAlign: "right", textTransform: "capitalize", maxWidth: "42%" },
  hospitalSpinner: { alignSelf: "flex-start", marginTop: 8 },
  idCardContactName: { color: "#fff", fontSize: 15, fontWeight: "700", marginTop: 8 },
  idCardPhone: { color: "#fff", fontSize: 21, fontWeight: "800", marginTop: 5 },
  idCardNoContact: { color: "#fff", fontSize: 14, marginTop: 8 },
  idCardCallButton: { alignItems: "center", justifyContent: "center", borderRadius: 11, minHeight: 43, paddingHorizontal: 12, marginTop: 12, backgroundColor: colors.green },
  idCardCallText: { color: "#fff", fontSize: 14, fontWeight: "800" },
  idCardFooter: { color: "#b9c9e2", fontSize: 12, textAlign: "center", marginTop: 18 },
  idCardMoreButton: { alignItems: "center", justifyContent: "center", minHeight: 42, marginTop: 8 },
  idCardMoreText: { color: "#d8e5f7", fontSize: 13, fontWeight: "700" },
  idCardFollowUp: { borderTopColor: "#3a4860", borderTopWidth: 1, marginTop: 10, paddingTop: 12 },
  idCardFollowUpTitle: { color: "#fff", fontSize: 16, fontWeight: "800" },
  idCardFollowUpText: { color: "#d8e5f7", fontSize: 13, lineHeight: 19, marginTop: 8 },
  idCardConsentText: { color: "#d8e5f7" },
  countdownCard: { alignItems: "center", paddingVertical: 26, borderColor: "#f0d4d6" },
  alertIcon: { alignItems: "center", justifyContent: "center", width: 48, height: 48, borderRadius: 24, backgroundColor: "#fff0f1", marginBottom: 14 },
  alertIconText: { color: colors.red, fontSize: 28, fontWeight: "800" },
  countdownHint: { color: colors.muted, fontSize: 14, marginTop: 10 },
  countdown: { color: colors.red, fontSize: 88, fontWeight: "800", textAlign: "center", marginVertical: 4 },
  defaultNote: { color: colors.muted, fontSize: 12, marginBottom: 10 },
  followUp: { borderTopColor: colors.border, borderTopWidth: 1, marginTop: 18, paddingTop: 18, width: "100%" },
  victimCount: { color: colors.text, fontSize: 14, fontWeight: "700", flex: 2, textAlign: "center" },
  footer: { color: colors.muted, fontSize: 11, lineHeight: 17, textAlign: "center", marginTop: 24, marginHorizontal: 8 },
});
