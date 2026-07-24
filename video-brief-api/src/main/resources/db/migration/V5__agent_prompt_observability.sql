ALTER TABLE model_invocation
    ADD COLUMN prompt_version VARCHAR(50) NULL AFTER model_name,
    ADD INDEX idx_invocation_prompt (stage_key, prompt_version, gmt_create);
