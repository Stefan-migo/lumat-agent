-- 087_notification_recipients.sql — global notification recipients per category and channel
-- (Initiative 1 T1; S1, S2, S3, S5, S19).
--
-- Recipients are configured explicitly by an admin from the panel: one row per
-- (category, channel, normalized value). No rows are seeded or imported from the
-- legacy `notify.owner_*` settings, and no legacy default address is created
-- implicitly. `value` stores the normalized WhatsApp number (+56 mobile) or
-- lowercase email address produced by `app.services.recipient_contacts`.

CREATE TABLE notification_recipients (
    id BIGSERIAL PRIMARY KEY,
    category TEXT NOT NULL
        CONSTRAINT ck_notification_recipients_category
        CHECK (category IN ('emergencies', 'emergency_reminders', 'costs', 'operational')),
    name TEXT NOT NULL,
    channel TEXT NOT NULL
        CONSTRAINT ck_notification_recipients_channel
        CHECK (channel IN ('whatsapp', 'email')),
    value TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by VARCHAR(100) NOT NULL,
    updated_by VARCHAR(100) NOT NULL,
    CONSTRAINT uq_notification_recipients_category_channel_value
        UNIQUE (category, channel, value)
);

GRANT SELECT, INSERT, UPDATE, DELETE ON notification_recipients TO app;
GRANT USAGE, SELECT ON SEQUENCE notification_recipients_id_seq TO app;

-- Rollback: DROP TABLE notification_recipients;
