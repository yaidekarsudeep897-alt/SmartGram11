CREATE TABLE IF NOT EXISTS complaint_image_analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL UNIQUE,
    tracking_id TEXT NOT NULL,
    image_path TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending', 'completed', 'unavailable')),
    detected_issue TEXT,
    damage_type TEXT,
    affected_infrastructure TEXT,
    severity TEXT
        CHECK(severity IS NULL OR severity IN ('Low', 'Medium', 'High', 'Critical')),
    safety_risks TEXT,
    image_quality TEXT,
    recommended_action TEXT,
    explanation TEXT,
    confidence REAL CHECK(confidence IS NULL OR confidence BETWEEN 0 AND 1),
    description_match TEXT,
    mismatch_detected INTEGER NOT NULL DEFAULT 0 CHECK(mismatch_detected IN (0, 1)),
    verification_status TEXT NOT NULL DEFAULT 'Pending'
        CHECK(verification_status IN ('Pending', 'Verified', 'Manual Verification')),
    model_name TEXT,
    error_message TEXT,
    analyzed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_complaint_image_analyses_tracking
    ON complaint_image_analyses(tracking_id);
