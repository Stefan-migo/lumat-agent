-- 089_backup_owner.sql — explicit backup owner capability (F2 S5).
--
-- Independent of the `admin` role: no admin gets it automatically. The partial
-- unique index enforces at most one owner at the database level, so a bug or a
-- manual UPDATE can never leave two owner accounts. Provisioning is CLI-only
-- (app/panel/provision_backup_owner.py), never an API body.
--
-- Existing table-level privileges granted in 001/003 already cover the new
-- column (no new grants needed).

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS backup_owner boolean NOT NULL DEFAULT false;

CREATE UNIQUE INDEX IF NOT EXISTS uq_users_single_backup_owner
    ON users (backup_owner)
    WHERE backup_owner;

-- Rollback: DROP INDEX uq_users_single_backup_owner; ALTER TABLE users DROP COLUMN backup_owner;
