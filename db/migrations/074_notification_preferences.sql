-- Stable event identity for historical-compatible panel notification filtering.
ALTER TABLE panel_notifications ADD COLUMN event varchar(80);

CREATE TABLE notification_preferences (
    id bigserial PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    event varchar(80) NOT NULL,
    enabled boolean NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_notification_preferences_user_event UNIQUE (user_id, event)
);

GRANT SELECT, INSERT, UPDATE, DELETE ON notification_preferences TO app;
GRANT USAGE, SELECT ON SEQUENCE notification_preferences_id_seq TO app;

-- Rollback: DROP TABLE notification_preferences; ALTER TABLE panel_notifications DROP COLUMN event;
