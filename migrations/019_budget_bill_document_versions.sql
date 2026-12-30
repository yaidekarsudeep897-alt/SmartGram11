CREATE TABLE IF NOT EXISTS budget_bill_document_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id INTEGER NOT NULL,
    document_type TEXT NOT NULL CHECK(document_type IN ('receipt', 'vendor_invoice', 'bank_payment_proof', 'cash_payment_voucher', 'work_completion_photo')),
    version_number INTEGER NOT NULL CHECK(version_number >= 1),
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    uploaded_by_officer_id INTEGER NOT NULL,
    resubmission_number INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (bill_id) REFERENCES budget_bill_submissions(id) ON DELETE CASCADE,
    FOREIGN KEY (uploaded_by_officer_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_budget_bill_doc_versions_bill
    ON budget_bill_document_versions(bill_id, document_type, version_number);
