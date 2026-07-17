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
    void migratesEmptyDatabaseThroughV4() throws Exception {
        try (HikariDataSource dataSource = dataSource()) {
            Flyway flyway = Flyway.configure().dataSource(dataSource)
                    .locations("classpath:db/migration").load();
            new DatabaseMigrationConfig().safeFlywayMigrationStrategy(dataSource).migrate(flyway);
            assertTrue(columnExists(dataSource, "agent_run", "visibility"));
            assertTrue(columnExists(dataSource, "video_analysis_task", "context_version"));
            assertTrue(tableExists(dataSource, "message_outbox"));
        }
    }

    @Test
    void baselinesCompleteV2AndRejectsPartialV2() throws Exception {
        try (HikariDataSource dataSource = dataSource()) {
            Flyway.configure().dataSource(dataSource).locations("classpath:db/migration")
                    .target(MigrationVersion.fromVersion("2")).load().migrate();
            try (Connection connection = dataSource.getConnection()) {
                connection.createStatement().execute("DROP TABLE flyway_schema_history");
            }
            Flyway flyway = Flyway.configure().dataSource(dataSource)
                    .locations("classpath:db/migration").load();
            new DatabaseMigrationConfig().safeFlywayMigrationStrategy(dataSource).migrate(flyway);
            assertTrue(tableExists(dataSource, "message_outbox"));
            resetDatabase(dataSource);
        }

        try (HikariDataSource dataSource = dataSource();
             Connection connection = dataSource.getConnection()) {
            connection.createStatement().execute("CREATE TABLE tb_user(id BIGINT PRIMARY KEY)");
            Flyway flyway = Flyway.configure().dataSource(dataSource)
                    .locations("classpath:db/migration").load();
            assertThrows(IllegalStateException.class,
                    () -> new DatabaseMigrationConfig().safeFlywayMigrationStrategy(dataSource).migrate(flyway));
            assertTrue(!tableExists(dataSource, "flyway_schema_history"));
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
}
