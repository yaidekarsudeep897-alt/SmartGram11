CREATE TABLE IF NOT EXISTS complaint_reopenings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL,
    citizen_id INTEGER NOT NULL,
    reopening_reason TEXT NOT NULL,
    explanation TEXT NOT NULL,
    evidence_filename TEXT,
    evidence_content_type TEXT,
    incident_date TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
    FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS repair_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL,
    officer_id INTEGER NOT NULL,
    before_photo_filename TEXT,
    before_photo_content_type TEXT,
    after_photo_filename TEXT,
    after_photo_content_type TEXT,
    repair_description TEXT NOT NULL,
    work_details TEXT,
    completion_date TEXT NOT NULL,
    verification_status TEXT NOT NULL DEFAULT 'Submitted'
        CHECK(verification_status IN ('Submitted', 'Approved', 'Rejected')),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
    FOREIGN KEY (officer_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS complaint_escalations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL,
    citizen_id INTEGER NOT NULL,
    gp_officer_id INTEGER,
    district_officer_id INTEGER,
    escalation_tracking_id TEXT NOT NULL UNIQUE,
    escalation_reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Escalated'
        CHECK(status IN ('Escalated', 'Under Investigation', 'Reassigned', 'Resolved', 'Rejected', 'Closed')),
    investigation_decision TEXT,
    action_taken TEXT,
    administrative_action TEXT,
    verifier_remarks TEXT,
    closed_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
    FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (gp_officer_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (district_officer_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS officer_explanations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    escalation_id INTEGER NOT NULL,
    officer_id INTEGER NOT NULL,
    explanation TEXT NOT NULL,
    requested_by INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (escalation_id) REFERENCES complaint_escalations(id) ON DELETE RESTRICT,
    FOREIGN KEY (officer_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (requested_by) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS complaint_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL,
    actor_id INTEGER,
    event_type TEXT NOT NULL,
    previous_status TEXT,
    new_status TEXT,
    details TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
    FOREIGN KEY (actor_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_complaint_reopenings_complaint
    ON complaint_reopenings(complaint_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_repair_evidence_complaint
    ON repair_evidence(complaint_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_complaint_escalations_status
    ON complaint_escalations(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_complaint_escalations_complaint
    ON complaint_escalations(complaint_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_complaint_history_complaint
    ON complaint_history(complaint_id, created_at, id);

CREATE TRIGGER IF NOT EXISTS complaint_history_no_update
BEFORE UPDATE ON complaint_history
BEGIN
    SELECT RAISE(ABORT, 'Complaint history is immutable');
END;

CREATE TRIGGER IF NOT EXISTS complaint_history_no_delete
BEFORE DELETE ON complaint_history
BEGIN
    SELECT RAISE(ABORT, 'Complaint history is immutable');
END;
