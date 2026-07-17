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
            return SchemaState.EMPTY;
        }
        if (m1 == M1_TABLES.size() && v2 == 0 && !columnExists(connection, "video_analysis_task", "version")) {
            return SchemaState.M1;
        }
        boolean v2Columns = columnExists(connection, "video_analysis_task", "version")
                && columnExists(connection, "upload_session", "auto_analyze");
        if (m1 == M1_TABLES.size() && v2 == V2_TABLES.size() && v2Columns) {
            return SchemaState.V2;
        }
        return SchemaState.PARTIAL;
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
