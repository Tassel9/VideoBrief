package com.videobrief.worker.integration;

import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Connection;
import com.rabbitmq.client.ConnectionFactory;
import com.rabbitmq.client.GetResponse;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.service.config.RedisTokenBucket;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import org.apache.ibatis.datasource.unpooled.UnpooledDataSource;
import org.apache.ibatis.mapping.Environment;
import org.apache.ibatis.session.Configuration;
import org.apache.ibatis.session.SqlSessionFactoryBuilder;
import org.apache.ibatis.transaction.jdbc.JdbcTransactionFactory;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.rabbit.connection.CachingConnectionFactory;
import org.springframework.amqp.rabbit.core.RabbitAdmin;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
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
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.function.Supplier;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

@Testcontainers
class InfrastructureRecoveryTest {

    @Container
    static final MySQLContainer<?> MYSQL = new MySQLContainer<>("mysql:8.0.43")
            .withDatabaseName("videobrief_test")
            .withUsername("test")
            .withPassword("test");

    @Container
    static final GenericContainer<?> REDIS = new GenericContainer<>(DockerImageName.parse("redis:7.4.7-alpine"))
            .withExposedPorts(6379);

    @Container
    static final RabbitMQContainer RABBIT = new RabbitMQContainer("rabbitmq:3.13.7-management-alpine");

    @Test
    void productionMapperRejectsOldWorkerAfterLeaseTakeover() throws Exception {
        try (var connection = DriverManager.getConnection(MYSQL.getJdbcUrl(), MYSQL.getUsername(), MYSQL.getPassword());
             var statement = connection.createStatement()) {
            statement.execute("""
                    CREATE TABLE video_analysis_task (
                      id BIGINT AUTO_INCREMENT PRIMARY KEY,
                      file_id BIGINT NOT NULL,
                      user_video_id BIGINT,
                      status VARCHAR(20) NOT NULL,
                      current_step VARCHAR(50),
                      progress INT DEFAULT 0,
                      retry_count INT DEFAULT 0,
                      error_msg VARCHAR(1000),
                      pipeline_version VARCHAR(50),
                      quality_status VARCHAR(20),
                      context_version VARCHAR(100),
                      lease_owner VARCHAR(100),
                      lease_expires_at DATETIME(6),
                      version INT NOT NULL DEFAULT 0,
                      gmt_create DATETIME(6),
                      gmt_modified DATETIME(6)
                    )
                    """);
            statement.executeUpdate("""
                    INSERT INTO video_analysis_task(file_id, status, version, gmt_create, gmt_modified)
                    VALUES (7, 'WAITING', 0, NOW(), NOW())
                    """);
        }

        UnpooledDataSource dataSource = new UnpooledDataSource(
                "com.mysql.cj.jdbc.Driver", MYSQL.getJdbcUrl(), MYSQL.getUsername(), MYSQL.getPassword());
        Configuration configuration = new Configuration(new Environment(
                "integration", new JdbcTransactionFactory(), dataSource));
        configuration.setMapUnderscoreToCamelCase(true);
        configuration.addMapper(VideoAnalysisTaskMapper.class);
        var factory = new SqlSessionFactoryBuilder().build(configuration);

        try (var session = factory.openSession(true)) {
            VideoAnalysisTaskMapper mapper = session.getMapper(VideoAnalysisTaskMapper.class);
            LocalDateTime now = LocalDateTime.now();
            assertEquals(1, mapper.claimLease(1L, "worker-old", now.plusSeconds(30), now));
            assertEquals(1, mapper.renewLease(1L, "worker-old", 1, 30));

            try (var connection = dataSource.getConnection(); var statement = connection.createStatement()) {
                statement.executeUpdate("UPDATE video_analysis_task SET lease_expires_at=DATE_SUB(NOW(), INTERVAL 1 SECOND) WHERE id=1");
            }
            assertEquals(1, mapper.claimLease(1L, "worker-new", now.plusSeconds(60), now));
            assertEquals(0, mapper.finishFenced(1L, "worker-old", 1,
                    "SUCCESS", "DONE", 100, "PASS", null));
            assertEquals(1, mapper.finishFenced(1L, "worker-new", 2,
                    "SUCCESS", "DONE", 100, "PASS", null));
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
    void productionRabbitTopologyAndConverterSupportDuplicatesLegacyAndDeadLetter() throws Exception {
        ConnectionFactory rawFactory = new ConnectionFactory();
        rawFactory.setUri(RABBIT.getAmqpUrl());
        CachingConnectionFactory springFactory = new CachingConnectionFactory(rawFactory);
        try {
            VideoAnalysisQueueConfig topology = new VideoAnalysisQueueConfig();
            RabbitAdmin admin = new RabbitAdmin(springFactory);
            admin.declareExchange(topology.videoAnalysisExchange());
            admin.declareQueue(topology.videoAnalysisQueue());
            admin.declareBinding(topology.videoAnalysisBinding());
            admin.declareQueue(topology.retry30sQueue());
            admin.declareBinding(topology.retry30sBinding());
            admin.declareQueue(topology.retry2mQueue());
            admin.declareBinding(topology.retry2mBinding());
            admin.declareQueue(topology.retry10mQueue());
            admin.declareBinding(topology.retry10mBinding());
            admin.declareQueue(topology.dlqQueue());
            admin.declareBinding(topology.dlqBinding());
            admin.declareQueue(topology.agentQueue());
            admin.declareBinding(topology.agentBinding());
            admin.declareQueue(topology.agentRetryQueue());
            admin.declareBinding(topology.agentRetryBinding());

            RabbitTemplate rabbit = new RabbitTemplate(springFactory);
            rabbit.setMessageConverter(topology.videoMessageConverter());
            VideoParseRequestedV2 event = VideoParseRequestedV2.of(7L, 8L,
                    "OUTBOX", "e".repeat(64));
            rabbit.convertAndSend(VideoAnalysisQueueConfig.EXCHANGE,
                    VideoAnalysisQueueConfig.ROUTING_KEY, event);
            rabbit.convertAndSend(VideoAnalysisQueueConfig.EXCHANGE,
                    VideoAnalysisQueueConfig.ROUTING_KEY, event);
            assertInstanceOf(VideoParseRequestedV2.class,
                    rabbit.receiveAndConvert(VideoAnalysisQueueConfig.QUEUE, 2_000));
            assertInstanceOf(VideoParseRequestedV2.class,
                    rabbit.receiveAndConvert(VideoAnalysisQueueConfig.QUEUE, 2_000));

            rabbit.convertAndSend(VideoAnalysisQueueConfig.EXCHANGE,
                    VideoAnalysisQueueConfig.ROUTING_KEY, 42L);
            assertEquals(42L, rabbit.receiveAndConvert(VideoAnalysisQueueConfig.QUEUE, 2_000));
            assertEquals(30_000, topology.retry30sQueue().getArguments().get("x-message-ttl"));
            assertEquals(VideoAnalysisQueueConfig.ROUTING_KEY,
                    topology.retry30sQueue().getArguments().get("x-dead-letter-routing-key"));

            try (Connection connection = rawFactory.newConnection(); Channel channel = connection.createChannel()) {
                byte[] body = "reject-production-route".getBytes(StandardCharsets.UTF_8);
                channel.basicPublish(VideoAnalysisQueueConfig.EXCHANGE,
                        VideoAnalysisQueueConfig.ROUTING_KEY, null, body);
                GetResponse received = await(() -> basicGet(channel,
                        VideoAnalysisQueueConfig.QUEUE, false), Duration.ofSeconds(5));
                assertNotNull(received);
                channel.basicReject(received.getEnvelope().getDeliveryTag(), false);
                GetResponse dead = await(() -> basicGet(channel,
                        VideoAnalysisQueueConfig.DLQ, true), Duration.ofSeconds(5));
                assertNotNull(dead);
                assertEquals("reject-production-route", new String(dead.getBody(), StandardCharsets.UTF_8));
            }
        } finally {
            springFactory.destroy();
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
