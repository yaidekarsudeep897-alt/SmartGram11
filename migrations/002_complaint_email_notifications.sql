CREATE TABLE IF NOT EXISTS complaint_email_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL,
    citizen_id INTEGER,
    recipient_email TEXT,
    subject TEXT NOT NULL,
    notification_type TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (delivery_status IN ('PENDING', 'SENT', 'FAILED')),
    error_message TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    claim_token TEXT,
    claimed_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sent_at TIMESTAMP,
    UNIQUE (complaint_id, notification_type),
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE CASCADE,
    FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_complaint_email_status_created
    ON complaint_email_notifications(delivery_status, created_at);
