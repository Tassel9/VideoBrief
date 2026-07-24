package com.videobrief.api.config;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import org.flywaydb.core.Flyway;
import org.flywaydb.core.api.MigrationVersion;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.MySQLContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;

import java.sql.Connection;
import java.sql.ResultSet;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

@Testcontainers
class HardeningMigrationIntegrationTest {
    @Container
    static final MySQLContainer<?> MYSQL = new MySQLContainer<>("mysql:8.0.43")
            .withUsername("videobrief")
            .withPassword("videobrief-test-password")
            .withDatabaseName("videobrief");

    @BeforeEach
    void cleanSchema() throws Exception {
        try (HikariDataSource dataSource = dataSource()) {
            resetDatabase(dataSource);
        }
    }

    @Test
    void migratesEmptyDatabaseThroughV6() throws Exception {
        try (HikariDataSource dataSource = dataSource()) {
            Flyway flyway = Flyway.configure().dataSource(dataSource)
                    .locations("classpath:db/migration").load();
            new DatabaseMigrationConfig().safeFlywayMigrationStrategy(dataSource).migrate(flyway);
            assertTrue(columnExists(dataSource, "agent_run", "visibility"));
            assertTrue(columnExists(dataSource, "video_analysis_task", "context_version"));
            assertTrue(columnExists(dataSource, "model_invocation", "prompt_version"));
            assertTrue(tableExists(dataSource, "message_outbox"));
            assertTrue(columnExists(dataSource, "message_outbox", "batch_token"));
            assertTrue(indexExists(dataSource, "agent_run", "idx_agent_owner_status"));
            assertTrue(indexExists(dataSource, "message_outbox", "idx_outbox_strict_order"));
            assertTrue(indexExists(dataSource, "message_outbox", "idx_outbox_claim_batch"));
            assertTrue(indexExists(dataSource, "message_outbox", "idx_outbox_status_created"));
            assertTrue(indexExists(dataSource, "message_outbox", "idx_outbox_terminal_retention"));
        }
    }

    @Test
    void baselinesPureM1ThroughV5() throws Exception {
        try (HikariDataSource dataSource = dataSource()) {
            migrateTo(dataSource, "1");
            dropHistory(dataSource);
            runStrategy(dataSource);
            assertTrue(tableExists(dataSource, "message_outbox"));
            assertEquals("6", installedVersion(dataSource));
        }
    }

    @Test
    void baselinesCompleteV2ThroughV5() throws Exception {
        try (HikariDataSource dataSource = dataSource()) {
            migrateTo(dataSource, "2");
            try (Connection connection = dataSource.getConnection()) {
                connection.createStatement().executeUpdate("""
                        INSERT INTO upload_session(upload_id,user_id,file_md5,file_name,file_size,
                            chunk_size,total_chunks,auto_analyze,status)
                        VALUES ('historical-abandoned',1,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                            'old.mp4',128,64,2,1,'ABANDONED')
                        """);
            }
            dropHistory(dataSource);
            runStrategy(dataSource);
            assertTrue(tableExists(dataSource, "message_outbox"));
            assertEquals("6", installedVersion(dataSource));
            try (Connection connection = dataSource.getConnection();
                 ResultSet row = connection.createStatement().executeQuery(
                         "SELECT cleanup_status,version FROM upload_session WHERE upload_id='historical-abandoned'")) {
                assertTrue(row.next());
                assertEquals("FAILED", row.getString("cleanup_status"));
                assertEquals(1, row.getInt("version"));
            }
        }
    }

    @Test
    void rejectsPartialAndDriftedV2BeforeWritingHistory() throws Exception {
        try (HikariDataSource dataSource = dataSource();
             Connection connection = dataSource.getConnection()) {
            connection.createStatement().execute("CREATE TABLE tb_user(id BIGINT PRIMARY KEY)");
            assertThrows(IllegalStateException.class,
                    () -> runStrategy(dataSource));
            assertFalse(tableExists(dataSource, "flyway_schema_history"));
            resetDatabase(dataSource);
        }

        try (HikariDataSource dataSource = dataSource()) {
            migrateTo(dataSource, "2");
            dropHistory(dataSource);
            try (Connection connection = dataSource.getConnection()) {
                connection.createStatement().execute(
                        "ALTER TABLE video_analysis_task MODIFY COLUMN version BIGINT NOT NULL DEFAULT 0");
            }
            assertThrows(IllegalStateException.class, () -> runStrategy(dataSource));
            assertFalse(tableExists(dataSource, "flyway_schema_history"));
            resetDatabase(dataSource);
        }

        try (HikariDataSource dataSource = dataSource()) {
            migrateTo(dataSource, "2");
            dropHistory(dataSource);
            try (Connection connection = dataSource.getConnection()) {
                connection.createStatement().execute("ALTER TABLE agent_run DROP INDEX uk_agent_request");
            }
            assertThrows(IllegalStateException.class, () -> runStrategy(dataSource));
            assertFalse(tableExists(dataSource, "flyway_schema_history"));
        }
    }

    @Test
    void validatesExistingHistoryAndRepeatedStartup() throws Exception {
        try (HikariDataSource dataSource = dataSource()) {
            runStrategy(dataSource);
            int historyRows = historyRows(dataSource);
            runStrategy(dataSource);
            assertEquals(historyRows, historyRows(dataSource));
            assertEquals("6", installedVersion(dataSource));
        }
    }

    @Test
    void serializesConcurrentApiBootstrapWithAdvisoryLock() throws Exception {
        CountDownLatch ready = new CountDownLatch(2);
        CountDownLatch start = new CountDownLatch(1);
        var executor = Executors.newFixedThreadPool(2);
        try {
            var first = executor.submit(() -> concurrentBootstrap(ready, start));
            var second = executor.submit(() -> concurrentBootstrap(ready, start));
            assertTrue(ready.await(10, TimeUnit.SECONDS));
            start.countDown();
            first.get(90, TimeUnit.SECONDS);
            second.get(90, TimeUnit.SECONDS);
        } finally {
            executor.shutdownNow();
        }
        try (HikariDataSource dataSource = dataSource()) {
            assertEquals("6", installedVersion(dataSource));
            assertEquals(8, historyRows(dataSource));
        }
    }

    private static Void concurrentBootstrap(CountDownLatch ready, CountDownLatch start) throws Exception {
        try (HikariDataSource dataSource = dataSource()) {
            ready.countDown();
            assertTrue(start.await(10, TimeUnit.SECONDS));
            runStrategy(dataSource);
            return null;
        }
    }

    private static void migrateTo(HikariDataSource dataSource, String version) {
        Flyway.configure().dataSource(dataSource).locations("classpath:db/migration")
                .target(MigrationVersion.fromVersion(version)).load().migrate();
    }

    private static void dropHistory(HikariDataSource dataSource) throws Exception {
        try (Connection connection = dataSource.getConnection()) {
            connection.createStatement().execute("DROP TABLE flyway_schema_history");
        }
    }

    private static void runStrategy(HikariDataSource dataSource) {
        Flyway flyway = Flyway.configure().dataSource(dataSource)
                .locations("classpath:db/migration").load();
        new DatabaseMigrationConfig().safeFlywayMigrationStrategy(dataSource).migrate(flyway);
    }

    private static String installedVersion(HikariDataSource dataSource) throws Exception {
        try (Connection connection = dataSource.getConnection();
             ResultSet rows = connection.createStatement().executeQuery(
                     "SELECT version FROM flyway_schema_history WHERE success=1 ORDER BY installed_rank DESC LIMIT 1")) {
            assertTrue(rows.next());
            return rows.getString(1);
        }
    }

    private static int historyRows(HikariDataSource dataSource) throws Exception {
        try (Connection connection = dataSource.getConnection();
             ResultSet rows = connection.createStatement().executeQuery(
                     "SELECT COUNT(*) FROM flyway_schema_history WHERE success=1")) {
            assertTrue(rows.next());
            return rows.getInt(1);
        }
    }

    private static HikariDataSource dataSource() {
        HikariConfig config = new HikariConfig();
        config.setJdbcUrl(MYSQL.getJdbcUrl());
        config.setUsername(MYSQL.getUsername());
        config.setPassword(MYSQL.getPassword());
        return new HikariDataSource(config);
    }

    private static void resetDatabase(HikariDataSource dataSource) throws Exception {
        try (Connection connection = dataSource.getConnection()) {
            List<String> tables = new ArrayList<>();
            try (ResultSet rows = connection.getMetaData().getTables(
                    connection.getCatalog(), null, "%", new String[]{"TABLE"})) {
                while (rows.next()) tables.add(rows.getString("TABLE_NAME"));
            }
            try (var statement = connection.createStatement()) {
                statement.execute("SET FOREIGN_KEY_CHECKS=0");
                for (String table : tables) {
                    statement.execute("DROP TABLE `" + table.replace("`", "``") + "`");
                }
                statement.execute("SET FOREIGN_KEY_CHECKS=1");
            }
        }
    }

    private static boolean tableExists(HikariDataSource dataSource, String table) throws Exception {
        try (Connection connection = dataSource.getConnection();
             ResultSet rows = connection.getMetaData().getTables(connection.getCatalog(), null,
                     table, new String[]{"TABLE"})) {
            return rows.next();
        }
    }

    private static boolean columnExists(HikariDataSource dataSource, String table, String column) throws Exception {
        try (Connection connection = dataSource.getConnection();
             ResultSet rows = connection.getMetaData().getColumns(connection.getCatalog(), null,
                     table, column)) {
            return rows.next();
        }
    }

    private static boolean indexExists(HikariDataSource dataSource, String table, String index) throws Exception {
        try (Connection connection = dataSource.getConnection();
             ResultSet rows = connection.getMetaData().getIndexInfo(connection.getCatalog(), null,
                     table, false, false)) {
            while (rows.next()) {
                if (index.equalsIgnoreCase(rows.getString("INDEX_NAME"))) return true;
            }
            return false;
        }
    }
}
