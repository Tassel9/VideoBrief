package com.example.server.config;

import org.springframework.beans.factory.InitializingBean;
import org.springframework.boot.sql.init.dependency.DependsOnDatabaseInitialization;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

@Component
@DependsOnDatabaseInitialization
public class RagSchemaInitializer implements InitializingBean {

    private final JdbcTemplate jdbcTemplate;

    public RagSchemaInitializer(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    @Override
    public void afterPropertiesSet() {
        createChunkTable();
        addMediaFileColumn("rag_index_status", "VARCHAR(32) DEFAULT 'NOT_INDEXED'");
        addMediaFileColumn("rag_index_error", "TEXT NULL");
        addMediaFileColumn("rag_indexed_at", "DATETIME NULL");
        addMediaFileColumn("rag_chunk_count", "INT DEFAULT 0");
        addMediaFileColumn("embedding_model", "VARCHAR(128) NULL");
        addMediaFileColumn("embedding_dimension", "INT NULL");
    }

    private void createChunkTable() {
        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS media_chunks (
                  id BIGINT PRIMARY KEY AUTO_INCREMENT,
                  media_id BIGINT NOT NULL,
                  user_id BIGINT NULL,
                  chunk_index INT NOT NULL,
                  content TEXT NOT NULL,
                  content_hash VARCHAR(64) NOT NULL,
                  vector_id VARCHAR(64) NOT NULL,
                  embedding_model VARCHAR(128) NOT NULL,
                  embedding_dimension INT NOT NULL,
                  start_time_ms BIGINT NULL,
                  end_time_ms BIGINT NULL,
                  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                  UNIQUE KEY uk_media_chunk (media_id, chunk_index),
                  KEY idx_media_user (media_id, user_id),
                  KEY idx_vector_id (vector_id)
                )
                """);
    }

    private void addMediaFileColumn(String columnName, String definition) {
        Integer count = jdbcTemplate.queryForObject(
                """
                SELECT COUNT(*)
                FROM information_schema.columns
                WHERE table_schema = DATABASE()
                  AND table_name = 'media_files'
                  AND column_name = ?
                """,
                Integer.class,
                columnName
        );
        if (count != null && count == 0) {
            jdbcTemplate.execute("ALTER TABLE media_files ADD COLUMN " + columnName + " " + definition);
        }
    }
}
