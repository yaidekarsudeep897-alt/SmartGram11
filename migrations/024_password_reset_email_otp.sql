CREATE TABLE IF NOT EXISTS password_reset_otp_challenges (
    challenge_hash TEXT PRIMARY KEY,
    user_id INTEGER,
    email_hash TEXT NOT NULL,
    otp_hash TEXT,
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    resend_count INTEGER NOT NULL DEFAULT 0,
    last_sent_at TEXT,
    verified_at TEXT,
    invalidated_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_password_reset_otp_user_created
    ON password_reset_otp_challenges(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_password_reset_otp_email_created
    ON password_reset_otp_challenges(email_hash, created_at);
