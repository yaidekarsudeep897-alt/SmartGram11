CREATE TABLE IF NOT EXISTS complaint_deletion_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL,
    tracking_id TEXT NOT NULL,
    registration_number TEXT,
    panchayat_id INTEGER NOT NULL,
    complaint_snapshot TEXT NOT NULL,
    complaint_logs TEXT NOT NULL,
    deleted_by_user_id INTEGER NOT NULL,
    deleted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (deleted_by_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_complaint_deletion_audit_tracking
    ON complaint_deletion_audit(tracking_id);
