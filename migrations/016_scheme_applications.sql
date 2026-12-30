BEGIN;
CREATE TABLE IF NOT EXISTS scheme_applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scheme_id INTEGER NOT NULL,
    citizen_id INTEGER NOT NULL,
    application_status TEXT NOT NULL DEFAULT 'Submitted'
        CHECK (application_status IN ('Submitted', 'Under Review', 'Approved', 'Rejected')),
    applicant_note TEXT,
    decision_note TEXT,
    reviewed_by_user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (scheme_id, citizen_id),
    FOREIGN KEY (scheme_id) REFERENCES government_schemes(id) ON DELETE CASCADE,
    FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (reviewed_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_scheme_applications_review ON scheme_applications(scheme_id, application_status, created_at);
COMMIT;
