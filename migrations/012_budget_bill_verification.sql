CREATE TABLE IF NOT EXISTS budget_bill_submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_number TEXT NOT NULL,
    project_name TEXT NOT NULL,
    panchayat_id INTEGER NOT NULL,
    vendor_name TEXT NOT NULL,
    payment_type TEXT NOT NULL CHECK(payment_type IN ('Cash', 'UPI', 'NEFT', 'RTGS', 'Cheque')),
    transaction_id TEXT,
    transaction_date TEXT NOT NULL,
    transaction_amount REAL NOT NULL CHECK(transaction_amount > 0),
    invoice_number TEXT,
    original_bill_filename TEXT,
    original_bill_stored_filename TEXT,
    original_bill_content_type TEXT,
    payment_proof_filename TEXT,
    payment_proof_stored_filename TEXT,
    payment_proof_content_type TEXT,
    work_completion_photo_filename TEXT,
    work_completion_photo_stored_filename TEXT,
    work_completion_photo_content_type TEXT,
    officer_remarks TEXT,
    submitted_by_officer_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'Submitted'
        CHECK(status IN ('Submitted', 'Under Review', 'Needs Correction', 'Verified', 'Rejected')),
    auto_validation_status TEXT NOT NULL DEFAULT 'REVIEW'
        CHECK(auto_validation_status IN ('PASS', 'REVIEW', 'FAIL')),
    auto_validation_results TEXT NOT NULL,
    verifier_id INTEGER,
    verified_at TEXT,
    verifier_remarks TEXT,
    verification_reference TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
    FOREIGN KEY (submitted_by_officer_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (verifier_id) REFERENCES users(id) ON DELETE SET NULL,
    UNIQUE(panchayat_id, bill_number),
    UNIQUE(transaction_id)
);

CREATE INDEX IF NOT EXISTS idx_budget_bill_submissions_panchayat_status
    ON budget_bill_submissions(panchayat_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_budget_bill_submissions_transaction_id
    ON budget_bill_submissions(transaction_id);

CREATE TABLE IF NOT EXISTS budget_bill_verification_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('Submitted', 'Started Review', 'Approved', 'Rejected', 'Correction Requested')),
    from_status TEXT,
    to_status TEXT NOT NULL,
    actor_id INTEGER NOT NULL,
    verifier_id INTEGER,
    remarks TEXT,
    ai_analysis_result TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (bill_id) REFERENCES budget_bill_submissions(id) ON DELETE CASCADE,
    FOREIGN KEY (actor_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (verifier_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_budget_bill_audit_bill_created
    ON budget_bill_verification_audit(bill_id, created_at, id);

CREATE TRIGGER IF NOT EXISTS budget_bill_audit_no_update
BEFORE UPDATE ON budget_bill_verification_audit
BEGIN
    SELECT RAISE(ABORT, 'Budget bill verification audit history is immutable');
END;

CREATE TRIGGER IF NOT EXISTS budget_bill_audit_no_delete
BEFORE DELETE ON budget_bill_verification_audit
BEGIN
    SELECT RAISE(ABORT, 'Budget bill verification audit history is immutable');
END;
