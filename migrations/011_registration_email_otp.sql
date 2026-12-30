CREATE TABLE IF NOT EXISTS pending_citizen_registrations (
    token_hash TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    phone TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    password_ciphertext TEXT NOT NULL,
    panchayat_id INTEGER NOT NULL,
    address TEXT,
    village_name TEXT,
    residential_address TEXT,
    state_id TEXT NOT NULL,
    district_id TEXT NOT NULL,
    taluk_id TEXT NOT NULL,
    gram_panchayat_id TEXT NOT NULL,
    otp_hash TEXT NOT NULL,
    otp_expires_at TEXT NOT NULL,
    otp_attempts INTEGER NOT NULL DEFAULT 0,
    resend_count INTEGER NOT NULL DEFAULT 0,
    last_sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_pending_citizen_registrations_expiry
    ON pending_citizen_registrations(otp_expires_at);
