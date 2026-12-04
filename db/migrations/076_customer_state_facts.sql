ALTER TABLE cases
    ADD COLUMN evaluation_started_at timestamptz,
    ADD COLUMN evaluation_started_by varchar(100);
