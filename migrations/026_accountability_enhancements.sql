-- 026_accountability_enhancements.sql
-- Extends the existing complaint accountability system with:
-- 1. Reused / recovered material tracking per repair submission
-- 2. Immutable District Officer action audit log
-- 3. Independent inspection assignments
-- 4. Deletion-protection triggers on submitted evidence and escalations

CREATE TABLE IF NOT EXISTS repair_materials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repair_evidence_id INTEGER NOT NULL,
    complaint_id INTEGER NOT NULL,
    material_name TEXT NOT NULL,
    quantity TEXT NOT NULL,
    source TEXT NOT NULL
        CHECK(source IN (
            'Reused / Recovered',
            'Available GP Stock',
            'New Purchase',
            'Donated / Community',
            'Other'
        )),
    is_reused INTEGER NOT NULL DEFAULT 0 CHECK(is_reused IN (0, 1)),
    estimated_cost REAL NOT NULL DEFAULT 0 CHECK(estimated_cost >= 0),
    suitability_notes TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (repair_evidence_id) REFERENCES repair_evidence(id) ON DELETE RESTRICT,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS district_action_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    escalation_id INTEGER NOT NULL,
    complaint_id INTEGER NOT NULL,
    district_officer_id INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    decision TEXT,
    reason TEXT,
    remarks TEXT,
    supporting_document_filename TEXT,
    supporting_document_content_type TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (escalation_id) REFERENCES complaint_escalations(id) ON DELETE RESTRICT,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
    FOREIGN KEY (district_officer_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS independent_inspections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    escalation_id INTEGER NOT NULL,
    complaint_id INTEGER NOT NULL,
    assigned_by INTEGER NOT NULL,
    inspector_name TEXT NOT NULL,
    inspector_contact TEXT,
    inspection_date TEXT,
    scope_notes TEXT,
    findings TEXT,
    status TEXT NOT NULL DEFAULT 'Assigned'
        CHECK(status IN ('Assigned', 'In Progress', 'Completed')),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (escalation_id) REFERENCES complaint_escalations(id) ON DELETE RESTRICT,
    FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
    FOREIGN KEY (assigned_by) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_repair_materials_repair
    ON repair_materials(repair_evidence_id);
CREATE INDEX IF NOT EXISTS idx_repair_materials_complaint
    ON repair_materials(complaint_id);
CREATE INDEX IF NOT EXISTS idx_district_action_audit_escalation
    ON district_action_audit(escalation_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_district_action_audit_complaint
    ON district_action_audit(complaint_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_independent_inspections_escalation
    ON independent_inspections(escalation_id, created_at DESC);

-- Prevent unauthorized tampering / deletion of audit log and submitted evidence
CREATE TRIGGER IF NOT EXISTS district_action_audit_no_update
BEFORE UPDATE ON district_action_audit
BEGIN
    SELECT RAISE(ABORT, 'District Officer action audit log is immutable');
END;

CREATE TRIGGER IF NOT EXISTS district_action_audit_no_delete
BEFORE DELETE ON district_action_audit
BEGIN
    SELECT RAISE(ABORT, 'District Officer action audit log is immutable');
END;

CREATE TRIGGER IF NOT EXISTS repair_evidence_no_delete
BEFORE DELETE ON repair_evidence
BEGIN
    SELECT RAISE(ABORT, 'Submitted repair evidence cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS repair_materials_no_delete
BEFORE DELETE ON repair_materials
BEGIN
    SELECT RAISE(ABORT, 'Submitted repair material records cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS complaint_escalations_no_delete
BEFORE DELETE ON complaint_escalations
BEGIN
    SELECT RAISE(ABORT, 'Complaint escalations cannot be deleted');
END;
