package com.videobrief.worker.integration;

import com.rabbitmq.client.AMQP;
import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Connection;
import com.rabbitmq.client.ConnectionFactory;
import com.rabbitmq.client.GetResponse;
import com.videobrief.service.config.RedisTokenBucket;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.MySQLContainer;
import org.testcontainers.containers.RabbitMQContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.utility.DockerImageName;

import java.nio.charset.StandardCharsets;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.time.Duration;
import java.util.HashMap;
import java.util.Map;
import java.util.function.Supplier;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

@Testcontainers(disabledWithoutDocker = true)
class InfrastructureRecoveryTest {

    @Container
    static final MySQLContainer<?> MYSQL = new MySQLContainer<>("mysql:8.0")
            .withDatabaseName("videobrief_test")
            .withUsername("test")
            .withPassword("test");

    @Container
    static final GenericContainer<?> REDIS = new GenericContainer<>(DockerImageName.parse("redis:7-alpine"))
            .withExposedPorts(6379);

    @Container
    static final RabbitMQContainer RABBIT = new RabbitMQContainer("rabbitmq:3.12-management-alpine");

    @Test
    void mysqlEnforcesRequestUniquenessAndLeaseCas() throws Exception {
        try (var connection = DriverManager.getConnection(MYSQL.getJdbcUrl(), MYSQL.getUsername(), MYSQL.getPassword());
             var statement = connection.createStatement()) {
            statement.execute("""
                    CREATE TABLE agent_run_test (
                      id BIGINT AUTO_INCREMENT PRIMARY KEY,
                      request_key VARCHAR(64) NOT NULL UNIQUE,
                      status VARCHAR(20) NOT NULL,
                      lease_owner VARCHAR(100),
                      lease_expires_at DATETIME,
                      version INT NOT NULL DEFAULT 0
                    )
                    """);
            statement.executeUpdate("INSERT INTO agent_run_test(request_key, status) VALUES ('same-request', 'WAITING')");
            assertThrows(SQLException.class, () -> statement.executeUpdate(
                    "INSERT INTO agent_run_test(request_key, status) VALUES ('same-request', 'WAITING')"));

            int first = statement.executeUpdate("""
                    UPDATE agent_run_test SET status='PROCESSING', lease_owner='worker-a',
                      lease_expires_at=DATE_ADD(NOW(), INTERVAL 2 MINUTE), version=version+1
                    WHERE request_key='same-request' AND status='WAITING' AND version=0
                    """);
            int duplicate = statement.executeUpdate("""
                    UPDATE agent_run_test SET status='PROCESSING', lease_owner='worker-b', version=version+1
                    WHERE request_key='same-request' AND status='WAITING' AND version=0
                    """);
            assertEquals(1, first);
            assertEquals(0, duplicate);
        }
    }

    @Test
    void redisLuaTokenBucketDeniesAfterCapacityIsConsumed() {
        LettuceConnectionFactory factory = new LettuceConnectionFactory(REDIS.getHost(), REDIS.getMappedPort(6379));
        factory.afterPropertiesSet();
        factory.start();
        try {
            RedisTokenBucket bucket = new RedisTokenBucket(new StringRedisTemplate(factory));
            assertTrue(bucket.tryAcquire("integration", 2, 0.01).allowed());
            assertTrue(bucket.tryAcquire("integration", 2, 0.01).allowed());
            RedisTokenBucket.TokenDecision denied = bucket.tryAcquire("integration", 2, 0.01);
            assertFalse(denied.allowed());
            assertTrue(denied.retryAfterMs() > 0);
        } finally {
            factory.destroy();
        }
    }

    @Test
    void rabbitMqDeliversDuplicatesRetriesAfterTtlAndDeadLettersRejectedMessages() throws Exception {
        ConnectionFactory factory = new ConnectionFactory();
        factory.setUri(RABBIT.getAmqpUrl());
        try (Connection connection = factory.newConnection(); Channel channel = connection.createChannel()) {
            String exchange = "it.video.exchange";
            String main = "it.video.main";
            String retry = "it.video.retry";
            String dlq = "it.video.dlq";
            channel.exchangeDeclare(exchange, "topic", false, true, null);

            Map<String, Object> mainArgs = new HashMap<>();
            mainArgs.put("x-dead-letter-exchange", exchange);
            mainArgs.put("x-dead-letter-routing-key", "dead");
            channel.queueDeclare(main, false, false, true, mainArgs);
            channel.queueBind(main, exchange, "parse");

            Map<String, Object> retryArgs = new HashMap<>();
            retryArgs.put("x-message-ttl", 150);
            retryArgs.put("x-dead-letter-exchange", exchange);
            retryArgs.put("x-dead-letter-routing-key", "parse");
            channel.queueDeclare(retry, false, false, true, retryArgs);
            channel.queueBind(retry, exchange, "retry");
            channel.queueDeclare(dlq, false, false, true, null);
            channel.queueBind(dlq, exchange, "dead");

            AMQP.BasicProperties duplicateProps = new AMQP.BasicProperties.Builder()
                    .messageId("same-idempotency-key")
                    .build();
            byte[] payload = "parse-request".getBytes(StandardCharsets.UTF_8);
            channel.basicPublish(exchange, "parse", duplicateProps, payload);
            channel.basicPublish(exchange, "parse", duplicateProps, payload);
            assertEquals("same-idempotency-key", channel.basicGet(main, true).getProps().getMessageId());
            assertEquals("same-idempotency-key", channel.basicGet(main, true).getProps().getMessageId());

            channel.basicPublish(exchange, "retry", null, "retry-me".getBytes(StandardCharsets.UTF_8));
            GetResponse retried = await(() -> basicGet(channel, main, true), Duration.ofSeconds(5));
            assertNotNull(retried);
            assertEquals("retry-me", new String(retried.getBody(), StandardCharsets.UTF_8));

            channel.basicPublish(exchange, "parse", null, "reject-me".getBytes(StandardCharsets.UTF_8));
            GetResponse rejected = await(() -> basicGet(channel, main, false), Duration.ofSeconds(2));
            assertNotNull(rejected);
            channel.basicReject(rejected.getEnvelope().getDeliveryTag(), false);
            GetResponse dead = await(() -> basicGet(channel, dlq, true), Duration.ofSeconds(5));
            assertNotNull(dead);
            assertEquals("reject-me", new String(dead.getBody(), StandardCharsets.UTF_8));
        }
    }

    private GetResponse basicGet(Channel channel, String queue, boolean autoAck) {
        try {
            return channel.basicGet(queue, autoAck);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private <T> T await(Supplier<T> supplier, Duration timeout) throws InterruptedException {
        long deadline = System.nanoTime() + timeout.toNanos();
        T value;
        while ((value = supplier.get()) == null && System.nanoTime() < deadline) {
            Thread.sleep(50);
        }
        return value;
    }
}
