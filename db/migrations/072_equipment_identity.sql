-- 072_equipment_identity.sql — distinguish verified equipment from conversation mentions.

ALTER TABLE customer_equipment
    ADD COLUMN identification_status VARCHAR(20),
    ADD COLUMN merged_into_id BIGINT REFERENCES customer_equipment (id),
    ADD COLUMN merged_by VARCHAR(100);

-- Historical rows have no evidence of operator confirmation.
UPDATE customer_equipment SET identification_status = 'unverified';
ALTER TABLE customer_equipment
    ALTER COLUMN identification_status SET NOT NULL,
    ADD CONSTRAINT ck_customer_equipment_identification_status
        CHECK (identification_status IN ('confirmed', 'pending', 'unverified'));
CREATE INDEX idx_customer_equipment_merged_into_id
    ON customer_equipment (merged_into_id) WHERE merged_into_id IS NOT NULL;

-- Rollback: DROP INDEX idx_customer_equipment_merged_into_id; ALTER TABLE customer_equipment DROP CONSTRAINT ck_customer_equipment_identification_status, DROP COLUMN merged_by, DROP COLUMN merged_into_id, DROP COLUMN identification_status;
