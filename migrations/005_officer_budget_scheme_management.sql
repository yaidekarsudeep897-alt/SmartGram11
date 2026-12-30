CREATE TABLE IF NOT EXISTS budget_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    panchayat_id INTEGER NOT NULL,
    created_by_officer_id INTEGER NOT NULL,
    financial_year TEXT NOT NULL,
    project_name TEXT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL,
    allocated_amount REAL NOT NULL CHECK(allocated_amount >= 0),
    expenditure_amount REAL NOT NULL DEFAULT 0 CHECK(expenditure_amount >= 0),
    remaining_balance REAL NOT NULL,
    is_published INTEGER NOT NULL DEFAULT 0 CHECK(is_published IN (0, 1)),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
    FOREIGN KEY (created_by_officer_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS budget_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    budget_record_id INTEGER NOT NULL,
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL UNIQUE,
    content_type TEXT NOT NULL,
    file_size INTEGER NOT NULL CHECK(file_size > 0),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (budget_record_id) REFERENCES budget_records(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_budget_records_panchayat_published
    ON budget_records(panchayat_id, is_published, financial_year);

CREATE INDEX IF NOT EXISTS idx_budget_documents_record
    ON budget_documents(budget_record_id);

CREATE INDEX IF NOT EXISTS idx_schemes_panchayat_published
    ON government_schemes(panchayat_id, is_published, category);
