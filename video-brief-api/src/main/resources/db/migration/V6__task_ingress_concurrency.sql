ALTER TABLE agent_run
    ADD INDEX idx_agent_owner_status (request_user_id, status, id),
    ADD INDEX idx_agent_dispatch_modified (status, gmt_modified, id);

ALTER TABLE message_outbox
    ADD COLUMN batch_token VARCHAR(36) NULL AFTER lease_owner,
    ADD INDEX idx_outbox_pending_order (status, next_attempt_at, gmt_create, id),
    ADD INDEX idx_outbox_expired_order (status, lease_expires_at, gmt_create, id),
    ADD INDEX idx_outbox_strict_order (aggregate_type, aggregate_id, aggregate_version, id, status),
    ADD INDEX idx_outbox_claim_batch (lease_owner, batch_token, status, gmt_create, id),
    ADD INDEX idx_outbox_status_created (status, gmt_create, id),
    ADD INDEX idx_outbox_terminal_retention (status, published_at, id);
