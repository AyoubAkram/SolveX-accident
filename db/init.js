// init.js : creates the collections, validators and indexes.
// Run:  mongosh "mongodb://localhost:27017/alert_system" init.js
// Safe to re-run: existing collections are updated with collMod.

const BLOOD = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"];
const STATUS = ["received", "dispatched", "arrived", "closed"];
const ROLES = ["dispatcher", "admin"];

const oidOrNull = { bsonType: ["objectId", "null"] };
const point = {
  bsonType: "object",
  required: ["type", "coordinates"],
  additionalProperties: false,
  properties: {
    type: { enum: ["Point"] },
    coordinates: { bsonType: "array", minItems: 2, maxItems: 2, items: { bsonType: "double" } }, // [lng, lat]
  },
};
const contact = {
  bsonType: "object",
  required: ["name", "phone", "relation"],
  additionalProperties: false,
  properties: {
    name: { bsonType: "string", minLength: 1 },
    phone: { bsonType: "string", minLength: 5 },
    relation: { bsonType: "string", minLength: 1 },
  },
};

const schemas = {
  // ---------- users (replaces "victim") ----------
  users: {
    bsonType: "object",
    required: ["username", "full_name", "password_hash", "medical_consent", "created_at"],
    additionalProperties: false,
    properties: {
      _id: { bsonType: "objectId" },
      username: { bsonType: "string", minLength: 3, maxLength: 40 },
      full_name: { bsonType: "string", minLength: 1 },
      password_hash: { bsonType: "string", pattern: "^\\$argon2id\\$" }, // Argon2id only, never plain text
      blood_type: { bsonType: ["string", "null"], enum: [...BLOOD, null] },
      age: { bsonType: ["int", "null"], minimum: 1, maximum: 120 },
      medical_conditions: {
        bsonType: "array",
        maxItems: 10,
        items: { bsonType: "string", minLength: 1, maxLength: 300 },
      },
      medical_consent: { bsonType: "bool" },
      consent_given_at: { bsonType: ["date", "null"] },
      emergency_contacts: { bsonType: "array", maxItems: 3, items: contact }, // max 3
      created_at: { bsonType: "date" },
    },
  },

  // ---------- hospitals ----------
  hospitals: {
    bsonType: "object",
    required: ["name", "location", "capabilities", "verification_status"],
    additionalProperties: false,
    properties: {
      _id: { bsonType: "objectId" },
      name: { bsonType: "string", minLength: 1 },
      location: point,
      address: { bsonType: "string" },
      phone: { bsonType: "string" },
      open_24h: { bsonType: "bool" },
      capabilities: { bsonType: "array", uniqueItems: true, items: { bsonType: "string", minLength: 1 } },
      beds_available: { bsonType: "int", minimum: 0 },
      availability_status: { enum: ["available", "limited", "unavailable", "unknown"] },
      verification_status: { enum: ["unverified", "verified"] },
    },
  },

  // ---------- staff ----------
  staff: {
    bsonType: "object",
    required: ["username", "password_hash", "role", "created_at"],
    additionalProperties: false,
    properties: {
      _id: { bsonType: "objectId" },
      username: { bsonType: "string", minLength: 3, maxLength: 40 },
      password_hash: { bsonType: "string", pattern: "^\\$argon2id\\$" },
      role: { enum: ROLES },
      hospital_id: oidOrNull, // at most one hospital
      created_at: { bsonType: "date" },
    },
  },

  // ---------- alerts ----------
  alerts: {
    bsonType: "object",
    required: ["id", "received_at", "status", "data", "analysis"],
    additionalProperties: false,
    properties: {
      _id: { bsonType: "objectId" },
      id: { bsonType: "string", minLength: 1, maxLength: 64 },
      user_id: { bsonType: "string", minLength: 1 }, // links authenticated mobile alerts to users._id
      idempotency_key: { bsonType: "string", minLength: 1, maxLength: 128 },
      hospital_name: { bsonType: "string", minLength: 1, maxLength: 200 },
      received_at: { bsonType: ["double", "int", "long"] },
      status: { enum: STATUS },
      data: {
        bsonType: "object",
        required: ["device_id", "lat", "lng", "source", "rollover", "victims"],
        additionalProperties: false,
        properties: {
          device_id: { bsonType: "string", minLength: 1, maxLength: 64 },
          lat: { bsonType: ["double", "int", "long"], minimum: -90, maximum: 90 },
          lng: { bsonType: ["double", "int", "long"], minimum: -180, maximum: 180 },
          accuracy: { bsonType: ["double", "int", "long", "null"], minimum: 0 },
          timestamp: { bsonType: ["double", "int", "long", "null"] },
          source: { enum: ["sensor", "simulated", "manual", "sms", "bystander"] },
          impact_g: { bsonType: ["double", "int", "long", "null"], minimum: 0, maximum: 500 },
          rollover: { bsonType: ["bool", "null"] },
          speed_before: { bsonType: ["double", "int", "long", "null"], minimum: 0, maximum: 400 },
          speed_after: { bsonType: ["double", "int", "long", "null"], minimum: 0, maximum: 400 },
          detection_confidence: { bsonType: ["double", "int", "long", "null"], minimum: 0, maximum: 1 },
          detection_reason: { bsonType: ["string", "null"], maxLength: 500 },
          conscious: { bsonType: ["bool", "null"] },
          bleeding: { bsonType: ["bool", "null"] },
          victims: { bsonType: "int", minimum: 1, maximum: 50 },
          heart_rate: { bsonType: ["int", "null"], minimum: 20, maximum: 250 },
          severity_level: { bsonType: ["string", "null"], enum: ["red", "orange", "green", null] },
          severity_score: { bsonType: ["int", "null"], minimum: 0, maximum: 100 },
          severity_reason: { bsonType: ["string", "null"], maxLength: 500 },
        },
      },
      analysis: { bsonType: "object" },
    },
  },
};

const hospitals = [
  {
    name: "Centre Hospitalier Universitaire Mustapha Pacha",
    latitude: 36.7566,
    longitude: 3.0543,
    capabilities: [
      "Urgences médico-chirurgicales",
      "Cardiologie",
      "Chirurgie générale",
      "Pédiatrie",
      "Oncologie",
      "Radiologie et Imagerie",
    ],
  },
  {
    name: "CHU Lamine Debaghine (ex-Bab El Oued)",
    latitude: 36.7812,
    longitude: 3.0334,
    capabilities: ["Neurologie", "Chirurgie viscérale", "Médecine interne", "Pédiatrie", "Urgences"],
  },
  {
    name: "CHU Issad Hassani de Beni Messous",
    latitude: 36.7725,
    longitude: 2.9758,
    capabilities: ["Traumatologie", "Gynécologie-Obstétrique", "Chirurgie pédiatrique", "Urgences"],
  },
  {
    name: "CHU Djillali Bounaâma de Douéra",
    latitude: 36.6711,
    longitude: 2.9464,
    capabilities: ["Grands brûlés", "Orthopédie", "Traumatologie", "Chirurgie réparatrice"],
  },
  {
    name: "EHS Salim Zemirli (El Harrach)",
    latitude: 36.7183,
    longitude: 3.1292,
    capabilities: ["Urgences médico-chirurgicales", "Neurochirurgie", "Orthopédie", "Réanimation"],
  },
  {
    name: "EHS El Hadi Flici (ex-El Kettar)",
    latitude: 36.7831,
    longitude: 3.0522,
    capabilities: ["Infectiologie", "Maladies transmissibles", "Pédiatrie infectieuse"],
  },
  {
    name: "Établissement Hospitalier Universitaire d'Oran (EHU 1er Novembre 1954)",
    latitude: 35.6911,
    longitude: -0.5847,
    capabilities: [
      "Chirurgie cardiovasculaire",
      "Greffe d'organes",
      "Oncologie",
      "Urgences avancées",
      "Imagerie de pointe",
    ],
  },
  {
    name: "CHU Dr Benzerdjeb d'Oran",
    latitude: 35.6983,
    longitude: -0.6458,
    capabilities: ["Médecine interne", "Pédiatrie", "Dermatologie", "Chirurgie générale"],
  },
  {
    name: "CHU Benbadis de Constantine",
    latitude: 36.3650,
    longitude: 6.6147,
    capabilities: ["Urgences majeures", "Neurochirurgie", "Pédiatrie", "Oncologie", "Chirurgie thoracique"],
  },
  {
    name: "CHU Dr Hassani Abdelkader de Sidi Bel Abbès",
    latitude: 35.1961,
    longitude: -0.6342,
    capabilities: ["Cardiologie", "Urgences", "Pédiatrie", "Traumatologie"],
  },
  {
    name: "CHU Saadna Mohamed Abdenour de Sétif",
    latitude: 36.1911,
    longitude: 5.4136,
    capabilities: ["Urgences médico-chirurgicales", "Oncologie (CAC)", "Cardiologie", "Neurologie"],
  },
  {
    name: "CHU Nedir Mohamed de Tizi Ouzou",
    latitude: 36.7119,
    longitude: 4.0458,
    capabilities: ["Chirurgie générale", "Gynécologie-Obstétrique", "Pediatrie", "Urgences"],
  },
  {
    name: "CHU Ibn Rochd d'Annaba",
    latitude: 36.9000,
    longitude: 7.7667,
    capabilities: ["Urgences", "Chirurgie cardiovasculaire", "Gynécologie", "Urologie"],
  },
  {
    name: "CHU Dr Tidjani Damerdji de Tlemcen",
    latitude: 34.8828,
    longitude: -1.3167,
    capabilities: ["Urgences", "Médecine interne", "Pédiatrie", "Chirurgie générale"],
  },
  {
    name: "CHU Abdelkader Treich de Batna",
    latitude: 35.5558,
    longitude: 6.1742,
    capabilities: ["Oncologie", "Chirurgie générale", "Urgences", "Cardiologie"],
  },
  {
    name: "EPH Mohamed Boudiaf de Ouargla",
    latitude: 31.9528,
    longitude: 5.3339,
    capabilities: ["Urgences", "Chirurgie générale", "Pédiatrie", "Maternité"],
  },
  {
    name: "EPH Boudjemaa Tourabi de Béchar",
    latitude: 31.6217,
    longitude: -2.2158,
    capabilities: ["Urgences médico-chirurgicales", "Médecine interne", "Pédiatrie"],
  },
  {
    name: "EPH Khelil Amrane de Béjaïa",
    latitude: 36.7511,
    longitude: 5.0567,
    capabilities: ["Urgences", "Chirurgie", "Médecine interne", "Pédiatrie"],
  },
  {
    name: "EPH Bachir Bennacer d'El Oued",
    latitude: 33.3683,
    longitude: 6.8672,
    capabilities: ["Urgences", "Chirurgie générale", "Maternité", "Pédiatrie"],
  },
  {
    name: "EPH Hmida Ben Adjila de Laghouat",
    latitude: 33.8000,
    longitude: 2.8651,
    capabilities: ["Urgences", "Traumatologie", "Pédiatrie", "Chirurgie"],
  },
];

const existing = db.getCollectionNames();
for (const [name, schema] of Object.entries(schemas)) {
  const validator = { $jsonSchema: schema };
  if (existing.includes(name)) {
    db.runCommand({ collMod: name, validator, validationLevel: "strict", validationAction: "error" });
  } else {
    db.createCollection(name, { validator, validationLevel: "strict", validationAction: "error" });
  }
  print("collection ready: " + name);
}

// ---------- indexes ----------
db.users.createIndex({ username: 1 }, { unique: true });
db.staff.createIndex({ username: 1 }, { unique: true });
db.hospitals.createIndex({ location: "2dsphere" });
db.hospitals.createIndex({ capabilities: 1 }); // multikey
db.hospitals.createIndex({ name: 1 }, { unique: true, name: "hospital_name_unique" });
const obsoleteAlertIndexes = new Set([
  "location_2dsphere",
  "status_1_created_at_-1",
  "user_id_1_created_at_-1",
  "hospital_id_1_status_1",
]);
for (const index of db.alerts.getIndexes()) {
  if (obsoleteAlertIndexes.has(index.name)) {
    db.alerts.dropIndex(index.name);
  }
}
db.alerts.createIndex({ id: 1 }, { unique: true, name: "api_alert_id_unique" }); // API alert ID
db.alerts.createIndex(
  { idempotency_key: 1 },
  { unique: true, sparse: true, name: "api_alert_idempotency_unique" },
);
db.alerts.createIndex(
  { status: 1, received_at: -1 },
  { name: "api_alert_status_received" },
); // dispatcher dashboard
db.alerts.createIndex(
  { "data.device_id": 1, received_at: -1 },
  { name: "api_alert_device_received" },
);
print("indexes ready");

const hospitalWrites = hospitals.map((hospital) => ({
  updateOne: {
    filter: { name: hospital.name },
    update: {
      $set: {
        name: hospital.name,
        location: {
          type: "Point",
          coordinates: [hospital.longitude, hospital.latitude],
        },
        capabilities: hospital.capabilities,
        verification_status: "unverified",
      },
      $setOnInsert: { availability_status: "unknown" },
    },
    upsert: true,
  },
}));
const hospitalResult = db.hospitals.bulkWrite(hospitalWrites, { ordered: true });
print(`hospital seed complete: ${hospitalResult.upsertedCount} inserted, ${hospitalResult.modifiedCount} updated`);
const availabilityMigration = db.hospitals.updateMany(
  { availability_status: { $exists: false } },
  { $set: { availability_status: "unknown" } },
);
print(`hospital availability initialized: ${availabilityMigration.modifiedCount} set to unknown`);
