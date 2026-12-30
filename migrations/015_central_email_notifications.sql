BEGIN;

CREATE TABLE IF NOT EXISTS email_notification_preferences (
    user_id INTEGER PRIMARY KEY,
    scheme_updates INTEGER NOT NULL DEFAULT 0 CHECK (scheme_updates IN (0, 1)),
    budget_updates INTEGER NOT NULL DEFAULT 0 CHECK (budget_updates IN (0, 1)),
    development_updates INTEGER NOT NULL DEFAULT 0 CHECK (development_updates IN (0, 1)),
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS email_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    recipient_user_id INTEGER,
    recipient_email TEXT NOT NULL,
    related_type TEXT,
    related_id TEXT,
    subject TEXT NOT NULL,
    plain_text TEXT NOT NULL,
    html_body TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (delivery_status IN ('PENDING', 'SENDING', 'SENT', 'FAILED')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sent_at TIMESTAMP,
    last_attempt_at TIMESTAMP,
    error_message TEXT,
    claim_token TEXT,
    claimed_at TIMESTAMP,
    FOREIGN KEY (recipient_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_email_notifications_status_created
    ON email_notifications(delivery_status, created_at);
CREATE INDEX IF NOT EXISTS idx_email_notifications_related
    ON email_notifications(related_type, related_id, event_type);

COMMIT;
