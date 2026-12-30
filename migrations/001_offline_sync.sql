CREATE TABLE IF NOT EXISTS offline_sync_records (
    client_uuid TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    panchayat_id INTEGER NOT NULL,
    record_type TEXT NOT NULL CHECK (record_type IN ('complaint', 'action')),
    complaint_id INTEGER NOT NULL,
    payload_hash TEXT NOT NULL,
    client_created_at TEXT NOT NULL,
    synced_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_offline_sync_user_time
    ON offline_sync_records(user_id, panchayat_id, synced_at);
CREATE INDEX IF NOT EXISTS idx_offline_sync_complaint
    ON offline_sync_records(complaint_id);

CREATE TABLE IF NOT EXISTS complaint_attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_uuid TEXT NOT NULL UNIQUE,
    complaint_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    panchayat_id INTEGER NOT NULL,
    stored_filename TEXT NOT NULL UNIQUE,
    content_type TEXT NOT NULL CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
    file_size INTEGER NOT NULL CHECK (file_size > 0),
    sha256 TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_complaint_attachments_complaint
    ON complaint_attachments(complaint_id, id);
