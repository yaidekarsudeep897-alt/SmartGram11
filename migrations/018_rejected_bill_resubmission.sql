CREATE TABLE IF NOT EXISTS budget_bill_deleted_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id INTEGER NOT NULL,
    bill_number TEXT NOT NULL,
    panchayat_id INTEGER NOT NULL,
    submitted_by_officer_id INTEGER NOT NULL,
    deleted_by_officer_id INTEGER NOT NULL,
    project_name TEXT NOT NULL,
    vendor_name TEXT NOT NULL,
    transaction_amount REAL NOT NULL,
    previous_rejection_reason TEXT,
    deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (bill_id) REFERENCES budget_bill_submissions(id) ON DELETE CASCADE,
    FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
    FOREIGN KEY (submitted_by_officer_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (deleted_by_officer_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_budget_bill_deleted_audit_panchayat
    ON budget_bill_deleted_audit(panchayat_id, deleted_at);
