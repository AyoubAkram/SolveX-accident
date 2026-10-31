# SolveX Expo app

This Expo app provides a refreshed El Salama experience for Android and iOS,
including account sign-up/sign-in, foreground GPS, motion-based crash detection,
automatic alert submission after the cancel countdown, local test alerts, and
follow-up details.

Accounts use the existing MongoDB `users` schema in the API database
(`SOLVEX_MONGODB_URI`, default `alert_system`): username, full name, Argon2id
password hash, age, blood type, and medical conditions. Health details are
stored in the profile only when the user explicitly consents; otherwise the
account is still created, but those details are not sent to the API or stored.
Signup also collects one emergency contact's name, phone number, and
relationship. The contact is stored in the existing `emergency_contacts`
array only when the separate contact-sharing consent is checked; otherwise
those fields are not sent to the API.
Sign in with a username, including
accounts created outside the mobile app. Login sessions are stored separately
in `user_sessions`; tokens expire after 30 days and only token hashes are
persisted. Alerts sent while signed in are associated with that account. The
current mobile session is held in memory, so sign in again after restarting or
reloading the app.

## Run on your phone

1. Install Node.js and the Expo Go app on your phone.
2. From PowerShell in this directory, copy `.env.example` to `.env` and replace
   the example address with your computer's LAN IPv4 address:

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

   For example, use `http://192.168.1.23:8000`, not `localhost`: on a phone,
   `localhost` refers to the phone itself. Keep the phone and computer on the
   same Wi-Fi network. The Expo tunnel only loads the app bundle; it does not
   tunnel API requests. A phone on LTE/mobile data cannot reach your PC's
   private LAN address.
3. In a separate PowerShell window at the repository root, start the local API
   so the phone can reach it. This disables API request authentication for this
   local prototype only:

   ```powershell
   $env:SOLVEX_CLIENT_KEYS = ""
   .\.venv\Scripts\python.exe -m uvicorn main:app --env-file .env --host 0.0.0.0 --port 8000
   ```

   Allow Python through Windows Firewall on your private network if prompted.
   Do not expose this unauthenticated development API to public networks.
   In VS Code, you can instead select **Terminal → Run Task → SolveX API
   (mobile signup)**. Keep that task terminal running while you use the app.
4. In this directory, install dependencies and start Expo:

   ```powershell
   npm.cmd install
   npx.cmd expo install expo-location expo-sensors expo-keep-awake expo-audio
   npx.cmd expo start --lan
   ```

5. Scan the QR code with Expo Go. Create an account or sign in, then accept the
   location permission prompt. After a confirmed crash, the emergency SOS sound
   plays repeatedly during the 15-second countdown and stops when the alert is
   cancelled or sent. The alert is sent automatically when the countdown ends
   using the current GPS fix and a default of one person. Once the API confirms
   delivery, the app shows an emergency ID with the user's name, consented
   blood type, and saved emergency-contact number; the number can be tapped to
   call. **I'm okay —
   cancel alert** stops the send. If you enter a blood type or emergency
   contact, signup now asks you to check the matching consent box instead of
   silently leaving those details off the responder card. If an account was
   created without saving those details, tap **Add missing profile details**
   on the emergency ID to add them later with separate consent.
   The emergency ID ranks up to three hospitals returned by the API using
   straight-line distance from the crash coordinates. Verification and
   availability are displayed beside each result; confirm facility status
   with dispatch before travelling.
   The initial sensor candidate threshold is 0.5 g; candidates still need a
   speed-drop or severe-impact confirmation before the alert countdown starts.
   **Simulate crash (test)** submits a marked test alert at the current position.

For a real sensor alert, the app also asks the API to send the case ID, severity,
victim details, and GPS/map location to the nearest verified hospital by driving
route. The hospital inbox and SMS backup are both notified immediately; the
backup does not wait for hospital staff to acknowledge the dashboard alert.
The emergency ID shows whether the SMS provider accepted the request; that
does not guarantee delivery. If Twilio rejects the message, the app shows its
provider error code; check that code in Twilio for account or recipient
restrictions. Test simulations never contact a hospital. SMS
requires verified hospital records with valid phone numbers and the server-side
Twilio settings described in the repository README. The seeded hospital records
are unverified demo data and cannot receive SMS. Hospital staff can sign in to
their isolated inbox at `/hospital/` using access codes configured privately on
the API server.

Motion sensing and location accuracy depend on the phone and device settings.
The app must remain open while detecting crashes. This prototype is not
safety-certified and must not be used for real emergency response.

## Run in a simulator

Start the API and Expo as above. Set `EXPO_PUBLIC_API_BASE_URL` in `.env` to
the API address reachable from the simulator. The Android emulator can usually
reach the host computer at `http://10.0.2.2:8000`; an iOS simulator can usually
use `http://127.0.0.1:8000`.
