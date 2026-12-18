-- 084_meta_templates.sql — read-only Meta template metadata snapshot (S7).
--
-- Cache of the WABA's WhatsApp templates as read from the Graph API: name,
-- language, category, approval status, Meta id, rejection reason, header/body
-- text and positional variable count, plus the batch sync timestamp. The cache
-- is re-constructible: a sync upserts every fetched template and deletes rows
-- absent from Meta. Local registry rows (NotificationTemplateVersion) stay a
-- separate table.

CREATE TABLE meta_templates (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    language TEXT NOT NULL,
    category TEXT NOT NULL,
    status TEXT NOT NULL,
    meta_template_id TEXT NOT NULL,
    rejected_reason TEXT,
    header TEXT,
    body TEXT NOT NULL,
    variable_count INTEGER NOT NULL,
    last_synced_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- DELETE is required: sync removes cache rows absent from the fetched Meta list
-- (the table is a re-constructible snapshot, S7).
GRANT SELECT, INSERT, UPDATE, DELETE ON meta_templates TO app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app;

-- Rollback: DROP TABLE meta_templates;
