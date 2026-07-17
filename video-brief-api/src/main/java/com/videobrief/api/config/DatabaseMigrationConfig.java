package com.videobrief.api.config;

import lombok.extern.slf4j.Slf4j;
import org.flywaydb.core.Flyway;
import org.flywaydb.core.api.MigrationVersion;
import org.springframework.boot.autoconfigure.flyway.FlywayMigrationStrategy;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.DatabaseMetaData;
import java.sql.ResultSet;
import java.sql.Statement;
import java.sql.Types;
import java.util.HashSet;
import java.util.Set;

@Slf4j
@Configuration
public class DatabaseMigrationConfig {
    private static final String LOCK_NAME = "videobrief-flyway-migration";
    private static final Set<String> M1_TABLES = Set.of("tb_user", "file_object", "user_video",
            "video_analysis_task", "upload_session", "transcript_segment", "video_summary");
    private static final Set<String> V2_TABLES = Set.of("ocr_segment", "video_context_segment",
            "agent_run", "agent_step", "analysis_checkpoint", "model_invocation", "structured_artifact");

    @Bean
    FlywayMigrationStrategy safeFlywayMigrationStrategy(DataSource dataSource) {
        return flyway -> {
            try {
                try (Connection lockConnection = dataSource.getConnection()) {
                    acquireLock(lockConnection);
                    try {
                        if (tableExists(lockConnection, "flyway_schema_history")) {
                            flyway.validate();
                            flyway.migrate();
                            return;
                        }
                        SchemaState state = classify(lockConnection);
                        log.info("Flyway preflight classified schema as {}", state);
                        switch (state) {
                            case EMPTY -> flyway.migrate();
                            case M1 -> baselineAndMigrate(dataSource, "1");
                            case V2 -> baselineAndMigrate(dataSource, "2");
                            case PARTIAL -> throw new IllegalStateException(
                                    "Database is partially migrated or drifted; refusing automatic Flyway baseline");
                        }
                    } finally {
                        releaseLock(lockConnection);
                    }
                }
            } catch (RuntimeException e) {
                throw e;
            } catch (Exception e) {
                throw new IllegalStateException("Database migration preflight failed", e);
            }
        };
    }

    private void baselineAndMigrate(DataSource dataSource, String version) {
        Flyway migration = Flyway.configure()
                .dataSource(dataSource)
                .locations("classpath:db/migration")
                .baselineVersion(MigrationVersion.fromVersion(version))
                .baselineDescription("VideoBrief existing V" + version + " baseline")
                .load();
        migration.baseline();
        migration.migrate();
        migration.validate();
    }

    private SchemaState classify(Connection connection) throws Exception {
        long m1 = M1_TABLES.stream().filter(name -> tableExistsUnchecked(connection, name)).count();
        long v2 = V2_TABLES.stream().filter(name -> tableExistsUnchecked(connection, name)).count();
        if (m1 == 0 && v2 == 0) {
            return userTables(connection).isEmpty() ? SchemaState.EMPTY : SchemaState.PARTIAL;
        }
        if (m1 == M1_TABLES.size() && v2 == 0
                && !columnExists(connection, "video_analysis_task", "version")
                && m1ManifestMatches(connection)) {
            return SchemaState.M1;
        }
        boolean v2Columns = columnExists(connection, "video_analysis_task", "version")
                && columnExists(connection, "upload_session", "auto_analyze");
        if (m1 == M1_TABLES.size() && v2 == V2_TABLES.size() && v2Columns
                && m1ManifestMatches(connection) && v2ManifestMatches(connection)) {
            return SchemaState.V2;
        }
        return SchemaState.PARTIAL;
    }

    private boolean m1ManifestMatches(Connection connection) throws Exception {
        return columnMatches(connection, "tb_user", "phone", Types.VARCHAR, 20, false)
                && columnMatches(connection, "file_object", "file_md5", Types.VARCHAR, 64, false)
                && columnMatches(connection, "video_analysis_task", "status", Types.VARCHAR, 20, false)
                && columnMatches(connection, "upload_session", "upload_id", Types.VARCHAR, 36, false)
                && indexExists(connection, "tb_user", "uk_user_phone", true)
                && indexExists(connection, "file_object", "uk_file_md5", true)
                && indexExists(connection, "video_analysis_task", "uk_task_file", true)
                && indexExists(connection, "upload_session", "uk_upload_id", true);
    }

    private boolean v2ManifestMatches(Connection connection) throws Exception {
        return columnMatches(connection, "video_analysis_task", "version", Types.INTEGER, 10, false)
                && columnMatches(connection, "agent_run", "request_key", Types.VARCHAR, 64, false)
                && columnMatches(connection, "video_context_segment", "context_hash", Types.VARCHAR, 64, false)
                && indexExists(connection, "agent_run", "uk_agent_request", true)
                && indexExists(connection, "video_context_segment", "idx_context_file_range", false);
    }

    private Set<String> userTables(Connection connection) throws Exception {
        Set<String> tables = new HashSet<>();
        try (ResultSet rows = connection.getMetaData().getTables(
                connection.getCatalog(), null, "%", new String[]{"TABLE"})) {
            while (rows.next()) {
                String name = rows.getString("TABLE_NAME");
                if (!"flyway_schema_history".equalsIgnoreCase(name)) tables.add(name.toLowerCase());
            }
        }
        return tables;
    }

    private boolean columnMatches(Connection connection, String table, String column,
                                  int jdbcType, int size, boolean nullable) throws Exception {
        try (ResultSet rows = connection.getMetaData().getColumns(
                connection.getCatalog(), null, table, column)) {
            if (!rows.next()) return false;
            int actualType = rows.getInt("DATA_TYPE");
            int actualSize = rows.getInt("COLUMN_SIZE");
            boolean actualNullable = rows.getInt("NULLABLE") != DatabaseMetaData.columnNoNulls;
            return actualType == jdbcType && actualSize == size && actualNullable == nullable;
        }
    }

    private boolean indexExists(Connection connection, String table, String index, boolean unique) throws Exception {
        try (ResultSet rows = connection.getMetaData().getIndexInfo(
                connection.getCatalog(), null, table, unique, false)) {
            while (rows.next()) {
                if (index.equalsIgnoreCase(rows.getString("INDEX_NAME"))
                        && (!unique || !rows.getBoolean("NON_UNIQUE"))) return true;
            }
        }
        return false;
    }

    private boolean tableExistsUnchecked(Connection connection, String table) {
        try {
            return tableExists(connection, table);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private boolean tableExists(Connection connection, String table) throws Exception {
        DatabaseMetaData metadata = connection.getMetaData();
        try (ResultSet rows = metadata.getTables(connection.getCatalog(), null, table, new String[]{"TABLE"})) {
            if (rows.next()) return true;
        }
        try (ResultSet rows = metadata.getTables(connection.getCatalog(), null, table.toUpperCase(), new String[]{"TABLE"})) {
            return rows.next();
        }
    }

    private boolean columnExists(Connection connection, String table, String column) throws Exception {
        try (ResultSet rows = connection.getMetaData().getColumns(connection.getCatalog(), null, table, column)) {
            if (rows.next()) return true;
        }
        try (ResultSet rows = connection.getMetaData().getColumns(connection.getCatalog(), null,
                table.toUpperCase(), column.toUpperCase())) {
            return rows.next();
        }
    }

    private void acquireLock(Connection connection) throws Exception {
        try (Statement statement = connection.createStatement();
             ResultSet rows = statement.executeQuery("SELECT GET_LOCK('" + LOCK_NAME + "', 60)")) {
            if (!rows.next() || rows.getInt(1) != 1) {
                throw new IllegalStateException("Timed out acquiring database migration lock");
            }
        }
    }

    private void releaseLock(Connection connection) {
        try (Statement statement = connection.createStatement()) {
            statement.execute("SELECT RELEASE_LOCK('" + LOCK_NAME + "')");
        } catch (Exception e) {
            log.warn("Failed to release database migration lock", e);
        }
    }

    private enum SchemaState { EMPTY, M1, V2, PARTIAL }
}
