CREATE TABLE IF NOT EXISTS login_otp_challenges (
    challenge_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    ip_hash TEXT NOT NULL,
    otp_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    resend_count INTEGER NOT NULL DEFAULT 0,
    last_sent_at TEXT NOT NULL,
    verified_at TEXT,
    consumed_at TEXT,
    invalidated_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_login_otp_user_created
    ON login_otp_challenges(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_login_otp_ip_created
    ON login_otp_challenges(ip_hash, created_at);
