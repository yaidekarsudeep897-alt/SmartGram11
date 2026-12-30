-- Restore complaint categories moved by the retired module migration.
-- The original subcategory was not recorded in the audit note, so use the
-- explicit "Other" value instead of inventing a more specific classification.
UPDATE complaints
SET category = 'School Problems',
    subcategory = 'Other School Problems',
    ai_predicted_category = CASE
        WHEN ai_predicted_category = 'Village Problems'
        THEN 'School Problems'
        ELSE ai_predicted_category
    END
WHERE category = 'Village Problems'
  AND subcategory = 'Other Village Problems'
  AND EXISTS (
      SELECT 1 FROM complaint_logs
      WHERE complaint_logs.complaint_id = complaints.id
        AND complaint_logs.notes LIKE 'Category migration: legacy School Problems%'
  );

UPDATE complaints
SET category = 'Health Problems',
    subcategory = 'Other Health Problems',
    ai_predicted_category = CASE
        WHEN ai_predicted_category = 'Village Problems'
        THEN 'Health Problems'
        ELSE ai_predicted_category
    END
WHERE category = 'Village Problems'
  AND subcategory = 'Other Village Problems'
  AND EXISTS (
      SELECT 1 FROM complaint_logs
      WHERE complaint_logs.complaint_id = complaints.id
        AND complaint_logs.notes LIKE 'Category migration: legacy Health Problems%'
  );
