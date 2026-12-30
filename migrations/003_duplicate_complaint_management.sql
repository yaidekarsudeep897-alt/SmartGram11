CREATE TABLE IF NOT EXISTS duplicate_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    duplicate_complaint_id INTEGER NOT NULL,
    original_complaint_id INTEGER NOT NULL,
    citizen_id INTEGER,
    reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 1000),
    explanation TEXT,
    report_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK(report_status IN ('PENDING', 'APPROVED', 'REJECTED')),
    reviewed_by INTEGER,
    reviewed_at TIMESTAMP,
    officer_remark TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK(duplicate_complaint_id != original_complaint_id),
    UNIQUE(duplicate_complaint_id, original_complaint_id),
    FOREIGN KEY (duplicate_complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
    FOREIGN KEY (original_complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
    FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (reviewed_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_duplicate_reports_status_created
    ON duplicate_reports(report_status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_duplicate_reports_duplicate_complaint
    ON duplicate_reports(duplicate_complaint_id);
CREATE INDEX IF NOT EXISTS idx_duplicate_reports_original_complaint
    ON duplicate_reports(original_complaint_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_duplicate_reports_one_pending_per_complaint
    ON duplicate_reports(duplicate_complaint_id)
    WHERE report_status = 'PENDING';

CREATE TRIGGER IF NOT EXISTS complaints_duplicate_relationship_insert_guard
BEFORE INSERT ON complaints
WHEN NEW.duplicate_of_complaint_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'duplicate relationship must stay within the same Gram Panchayat')
    WHERE NOT EXISTS (
        SELECT 1
        FROM complaints original
        WHERE original.id = NEW.duplicate_of_complaint_id
          AND original.panchayat_id = NEW.panchayat_id
          AND original.status != 'DUPLICATE'
          AND original.duplicate_of_complaint_id IS NULL
    );
    SELECT RAISE(ABORT, 'circular duplicate relationship')
    WHERE EXISTS (
        WITH RECURSIVE duplicate_chain(id) AS (
            SELECT NEW.duplicate_of_complaint_id
            UNION
            SELECT c.duplicate_of_complaint_id
            FROM complaints c
            JOIN duplicate_chain chain ON c.id = chain.id
            WHERE c.duplicate_of_complaint_id IS NOT NULL
        )
        SELECT 1 FROM duplicate_chain WHERE id = NEW.id
    );
END;

CREATE TRIGGER IF NOT EXISTS complaints_duplicate_relationship_update_guard
BEFORE UPDATE OF duplicate_of_complaint_id, panchayat_id ON complaints
WHEN NEW.duplicate_of_complaint_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'duplicate relationship must stay within the same Gram Panchayat')
    WHERE NOT EXISTS (
        SELECT 1
        FROM complaints original
        WHERE original.id = NEW.duplicate_of_complaint_id
          AND original.panchayat_id = NEW.panchayat_id
          AND original.status != 'DUPLICATE'
          AND original.duplicate_of_complaint_id IS NULL
    );
    SELECT RAISE(ABORT, 'circular duplicate relationship')
    WHERE EXISTS (
        WITH RECURSIVE duplicate_chain(id) AS (
            SELECT NEW.duplicate_of_complaint_id
            UNION
            SELECT c.duplicate_of_complaint_id
            FROM complaints c
            JOIN duplicate_chain chain ON c.id = chain.id
            WHERE c.duplicate_of_complaint_id IS NOT NULL
        )
        SELECT 1 FROM duplicate_chain WHERE id = NEW.id
    );
END;

CREATE TABLE IF NOT EXISTS duplicate_report_email_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    notification_type TEXT NOT NULL CHECK(notification_type IN ('APPROVED', 'REJECTED')),
    recipient_email TEXT,
    subject TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK(delivery_status IN ('PENDING', 'SENT', 'FAILED')),
    error_message TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sent_at TIMESTAMP,
    UNIQUE(report_id, notification_type),
    FOREIGN KEY (report_id) REFERENCES duplicate_reports(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_duplicate_report_email_status_created
    ON duplicate_report_email_notifications(delivery_status, created_at DESC);
