CREATE INDEX IF NOT EXISTS idx_health_camps_panchayat_publication
    ON health_camps(panchayat_id, is_published, camp_date);

CREATE INDEX IF NOT EXISTS idx_health_camp_registrations_camp_citizen
    ON health_camp_registrations(camp_id, citizen_id);

CREATE INDEX IF NOT EXISTS idx_health_camp_registrations_citizen
    ON health_camp_registrations(citizen_id, created_at DESC);

CREATE TRIGGER IF NOT EXISTS prevent_duplicate_health_camp_registration
BEFORE INSERT ON health_camp_registrations
FOR EACH ROW
WHEN EXISTS (
    SELECT 1 FROM health_camp_registrations
    WHERE camp_id = NEW.camp_id AND citizen_id = NEW.citizen_id
)
BEGIN
    SELECT RAISE(ABORT, 'Citizen is already registered for this health camp');
END;
