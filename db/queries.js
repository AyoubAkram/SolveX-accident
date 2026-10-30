// queries.js : the main queries the app needs. Run in mongosh, or copy into your API code.

// Hospital names, coordinates, and capabilities are user-provided and unverified.
// 1. Nearest Algiers hospital tagged for traumatology (alert at lng 3.0582, lat 36.7701)
db.hospitals.find({
  capabilities: "Traumatologie",
  location: { $near: { $geometry: { type: "Point", coordinates: [3.0582, 36.7701] }, $maxDistance: 20000 } },
}).limit(3);

// 2. Dispatcher dashboard: open alerts, newest first
db.alerts.find({ status: { $ne: "closed" } }).sort({ received_at: -1 });

// 3. Build the medical snapshot at alert time (only if consent is on)
//    const u = db.users.findOne({ _id: userId });
//    const snapshot = u && u.medical_consent
//      ? { blood_type: u.blood_type, contacts: u.emergency_contacts, captured_at: new Date() }
//      : null;

// 4. Atomic status transition using the API's current status values
//    db.alerts.updateOne(
//      { id: alertId, status: "received" },
//      { $set: { status: "dispatched" } },
//    );

// 5. Login lookup (never project password_hash back to the client)
//    db.users.findOne({ username: "yacine_b" });
//    return only { _id, username, full_name } after verifying the Argon2id hash.

// 6. Check that the validators work (each must FAIL):
//    db.users.insertOne({ username: "x1x", full_name: "T", password_hash: "plain", medical_consent: false, created_at: new Date() });
//    db.users.insertOne({ username: "abc", full_name: "T", password_hash: "$argon2id$x", blood_type: "Z+", medical_consent: false, created_at: new Date() });
