ALTER TABLE analysis_tasks
    ADD COLUMN report_reuse_claim VARCHAR(220) NULL,
    ADD COLUMN asset_reuse_claim VARCHAR(220) NULL;
