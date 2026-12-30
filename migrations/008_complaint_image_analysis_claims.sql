CREATE TABLE IF NOT EXISTS complaint_image_analysis_claims (
    complaint_id INTEGER PRIMARY KEY,
    claimed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE CASCADE
);
