package com.example.server.service;

import com.example.server.dto.AgentState;
import com.example.server.dto.AnalysisMode;
import com.example.server.dto.AnalysisResult;
import com.example.server.dto.AnalysisTaskMsg;
import com.example.server.dto.VideoContext;
import com.example.server.entity.AnalysisTask;
import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.repository.AgentCheckpointRepository;
import com.example.server.service.mode.ModeRegistry;
import com.example.server.utils.AnalysisTaskKeys;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.ConsumeConcurrentlyStatus;
import org.apache.rocketmq.client.consumer.listener.MessageListenerConcurrently;
import org.apache.rocketmq.client.producer.DefaultMQProducer;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.common.consumer.ConsumeFromWhere;
import org.apache.rocketmq.common.message.Message;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.redisson.Redisson;
import org.redisson.api.RedissonClient;
import org.redisson.config.Config;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Opt-in integration tests. Use disposable middleware; each test creates a fresh MySQL schema. */
@EnabledIfSystemProperty(named = "analysis.reuse.integration", matches = "true")
class AnalysisReuseBrokerTest extends AnalysisTaskTestSupport {
    private static final String SAME_HASH = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    private static final String SHORT_GOAL = "概括";
    private static final String REVIEW_GOAL = "提取审查要点";
    private final VideoContextService parser = mock(VideoContextService.class);
    private final AgentLoopService agent = mock(AgentLoopService.class);
    private final Map<Long, String> hashes = new ConcurrentHashMap<>();
    private final Map<Long, Long> parkedNanos = new ConcurrentHashMap<>();
    private final AtomicInteger parses = new AtomicInteger();
    private HikariDataSource pool;
    private LettuceConnectionFactory redisConnection;
    private DefaultMQProducer producer;
    private DefaultMQPushConsumer listener;
    private RedissonClient redisson;

    @Override
    @BeforeEach
    void databaseAndConsumerDependencies() throws Exception {
        String suffix = UUID.randomUUID().toString().replace("-", "");
        String schema = "dovideo_reuse_" + suffix;
        int mysqlPort = Integer.getInteger("analysis.reuse.mysql-port", 23367);
        String password = System.getenv("DOVIDEO_REUSE_TEST_MYSQL_PASSWORD");
        var admin = new DriverManagerDataSource("jdbc:mysql://127.0.0.1:" + mysqlPort + "/", "root", password);
        new JdbcTemplate(admin).execute("CREATE DATABASE " + schema + " CHARACTER SET utf8mb4");
        var configuration = new HikariConfig();
        configuration.setJdbcUrl("jdbc:mysql://127.0.0.1:" + mysqlPort + "/" + schema);
        configuration.setUsername("root");
        configuration.setPassword(password);
        configuration.setMaximumPoolSize(8);
        pool = new HikariDataSource(configuration);
        Flyway.configure().dataSource(pool).load().migrate();
        initializeMappers(pool);
        assertEquals("REPEATABLE-READ", jdbc.queryForObject("SELECT @@transaction_isolation", String.class));

        int redisPort = Integer.getInteger("analysis.reuse.redis-port", 26387);
        redisConnection = new LettuceConnectionFactory("127.0.0.1", redisPort);
        redisConnection.afterPropertiesSet();
        redis = new StringRedisTemplate(redisConnection);
        assertEquals("PONG", redis.execute((org.springframework.data.redis.core.RedisCallback<String>) c -> c.ping()));
        var repository = transactional(new AgentCheckpointRepository(redis, json, checkpointMapper));
        // Distinct namespace per scenario keeps Redis fixtures isolated.
        String mode = System.getProperty("analysis.reuse.coordinator", "local");
        if ("redisson".equals(mode)) {
            var config = new Config();
            config.useSingleServer().setAddress("redis://127.0.0.1:" + redisPort);
            redisson = Redisson.create(config);
        }
        reuse = new AnalysisReuseService("bench-" + suffix.substring(0, 12));
        reuse.configure(mode, redisson, jdbc, new TransactionTemplate(new DataSourceTransactionManager(pool)));
        checkpoints = new AgentCheckpointService(redis, json, repository, reuse);
        tasks = transactionalTasks(mapper);
        var mediaMapper = mock(MediaFileMapper.class);
        when(mediaMapper.selectById(anyLong())).thenAnswer(call -> {
            long id = call.getArgument(0);
            var file = new MediaFile();
            file.setId(id);
            file.setFilePath("sample-" + id + ".mp4");
            return file;
        });
        when(media.exists(anyLong())).thenReturn(true);
        when(media.contentHash(anyLong())).thenAnswer(call -> hashes.get((Long) call.getArgument(0)));
        when(parser.build(anyString(), anyString(), anyString())).thenAnswer(call -> parse(call.getArgument(1)));
        when(agent.run(anyLong(), any(VideoContext.class), any())).thenAnswer(call ->
                completeReport(call.getArgument(0), call.<VideoContext>getArgument(1).userGoal()));
        ai = new AiService(mediaMapper, parser, null, agent, checkpoints, new AgentTelemetry(redis, json),
                media, events, reuse, redis, mock(ModeRegistry.class));

        String nameserver = System.getProperty("analysis.broker.address", "127.0.0.1:25176");
        String topic = "VideoReuse" + suffix;
        producer = new DefaultMQProducer("VideoReuseProducer" + suffix);
        producer.setNamesrvAddr(nameserver);
        producer.setVipChannelEnabled(false);
        producer.start();
        producer.createTopic("TBW102", topic, 4, Map.of());
        doAnswer(call -> {
            var message = new Message(topic, json.writeValueAsBytes(call.getArgument(1, AnalysisTaskMsg.class)));
            assertEquals(SendStatus.SEND_OK, producer.send(message).getSendStatus());
            return null;
        }).when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        var handler = consumer();
        listener = new DefaultMQPushConsumer("VideoReuseConsumer" + suffix);
        listener.setNamesrvAddr(nameserver);
        listener.setConsumeFromWhere(ConsumeFromWhere.CONSUME_FROM_FIRST_OFFSET);
        listener.setPostSubscriptionWhenPull(true);
        handler.prepareStart(listener);
        listener.subscribe(topic, "*");
        listener.registerMessageListener((MessageListenerConcurrently) (messages, context) -> {
            for (var message : messages) {
                try {
                    var task = json.readValue(message.getBody(), AnalysisTaskMsg.class);
                    long started = System.nanoTime();
                    handler.onMessage(message);
                    long elapsed = System.nanoTime() - started;
                    if (status(task.getTaskId()).equals(AnalysisTask.WAITING_REUSE)) {
                        parkedNanos.put(task.getMediaId(), elapsed);
                    }
                } catch (Exception e) {
                    return ConsumeConcurrentlyStatus.RECONSUME_LATER;
                }
            }
            return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
        });
        listener.start();
    }

    @AfterEach
    void closeInfrastructureClients() {
        if (listener != null) listener.shutdown();
        if (producer != null) producer.shutdown();
        if (redisson != null) redisson.shutdown();
        if (redisConnection != null) redisConnection.destroy();
        if (pool != null) pool.close();
    }

    @Test
    void fiveConcurrentDeliveriesElectOneReportLeader() throws Exception {
        var finish = new CountDownLatch(1);
        doAnswer(call -> {
            assertTrue(finish.await(15, TimeUnit.SECONDS));
            return completeReport(call.getArgument(0), SHORT_GOAL);
        }).when(agent).run(anyLong(), any(VideoContext.class), any());
        var group = sameContent(5);
        try {
            dispatchTogether(group);
            await(() -> count(group, AnalysisTask.RUNNING) == 1 && count(group, AnalysisTask.WAITING_REUSE) == 4);
            assertClaimLockReleased(AnalysisTaskKeys.completed(reuse.contentScope(SAME_HASH), group.getFirst().getGoalDigest()));
        } finally {
            finish.countDown();
        }
        drain(group);
        assertEquals(1, parses.get());
        assertEquals(1, modelCalls.get());
        System.out.println("REUSE_LIVE elected=1 parked=4 completed=5 parses=1 models=1");
    }

    @Test
    void failedLeaderLeavesOneReplacementAndReusesItsResult() throws Exception {
        var releaseFirst = new CountDownLatch(1);
        var releaseSecond = new CountDownLatch(1);
        var attempts = new AtomicInteger();
        doAnswer(call -> {
            if (attempts.incrementAndGet() == 1) {
                assertTrue(releaseFirst.await(15, TimeUnit.SECONDS));
                throw new IllegalArgumentException("forced report failure");
            }
            assertTrue(releaseSecond.await(15, TimeUnit.SECONDS));
            return completeReport(call.getArgument(0), SHORT_GOAL);
        }).when(agent).run(anyLong(), any(VideoContext.class), any());
        var group = sameContent(5);
        try {
            dispatchTogether(group);
            await(() -> count(group, AnalysisTask.WAITING_REUSE) == 4);
            releaseFirst.countDown();
            await(() -> count(group, AnalysisTask.FAILED) == 1);
            await(() -> {
                recovery().dispatchPending();
                return attempts.get() == 2 && count(group, AnalysisTask.WAITING_REUSE) == 3;
            });
        } finally {
            releaseFirst.countDown();
            releaseSecond.countDown();
        }
        await(() -> {
            recovery().dispatchPending();
            return count(group, AnalysisTask.SUCCESS) == 4;
        });
        assertEquals(2, attempts.get());
        assertEquals(1, parses.get());
        System.out.println("REUSE_LIVE failed=1 replacements=1 parked_after_replacement=3 completed=4 parses=1");
    }

    @Test
    void differentGoalsUseOneContextAndProduceDistinctReports() throws Exception {
        var finishParse = new CountDownLatch(1);
        doAnswer(call -> {
            assertTrue(finishParse.await(15, TimeUnit.SECONDS));
            return parse(call.getArgument(1));
        }).when(parser).build(anyString(), anyString(), anyString());
        var group = List.of(createTask(1L, SAME_HASH, SHORT_GOAL), createTask(2L, SAME_HASH, REVIEW_GOAL));
        try {
            dispatchTogether(group);
            await(() -> count(group, AnalysisTask.WAITING_REUSE) == 1);
            assertClaimLockReleased(AnalysisTaskKeys.contextOwner(reuse.contentScope(SAME_HASH)));
        } finally {
            finishParse.countDown();
        }
        drain(group);
        assertEquals(1, parses.get());
        assertEquals(2, modelCalls.get());
        for (var submitted : group) {
            assertEquals(submitted.getUserGoal(), tasks.result(tasks.require(submitted.getTaskId())).result().title());
        }
        System.out.println("REUSE_LIVE goals=2 parses=1 distinct_reports=2");
    }

    @Test
    void duplicateBurstLeavesThreadsForUnrelatedVideos() throws Exception {
        var finish = new CountDownLatch(1);
        var firstStarted = new CountDownLatch(1);
        doAnswer(call -> {
            firstStarted.countDown();
            assertTrue(finish.await(15, TimeUnit.SECONDS));
            return completeReport(1L, SHORT_GOAL);
        }).when(agent).run(eq(1L), any(VideoContext.class), any());
        var hot = sameContent(10);
        var unrelated = IntStream.rangeClosed(11, 14).mapToObj(id ->
                createTask((long) id, String.format("%032x", id), SHORT_GOAL)).toList();
        try {
            recovery().dispatch(hot.getFirst());
            assertTrue(firstStarted.await(10, TimeUnit.SECONDS));
            for (var task : hot.subList(1, hot.size())) recovery().dispatch(task);
            long started = System.nanoTime();
            for (var task : unrelated) recovery().dispatch(task);
            await(() -> count(unrelated, AnalysisTask.SUCCESS) == 4 && parkedNanos.size() == 9);
            assertEquals(AnalysisTask.RUNNING, status(hot.getFirst().getTaskId()));
            long[] delays = parkedNanos.values().stream().mapToLong(Long::longValue).toArray();
            Arrays.sort(delays);
            System.out.printf(java.util.Locale.ROOT, "REUSE_LIVE workers=4 parked=9 parked_max_ms=%.1f unrelated=4 unrelated_observed_ms=%.1f%n",
                    delays[delays.length - 1] / 1e6, (System.nanoTime() - started) / 1e6);
        } finally {
            finish.countDown();
        }
        drain(hot);
        assertEquals(5, modelCalls.get());
        assertEquals(5, parses.get());
    }

    private VideoContext parse(String goal) {
        parses.incrementAndGet();
        return new VideoContext("sample.mp4", goal, List.of());
    }

    private void assertClaimLockReleased(String key) {
        if (redisson != null) assertFalse(redisson.getLock("dovid:reuse:claim:" + key).isLocked());
    }

    private AgentState completeReport(long mediaId, String goal) {
        modelCalls.incrementAndGet();
        var result = new AgentState(goal, null,
                new AnalysisResult(goal, List.of(), List.of(), List.of(), List.of()), null, 1);
        checkpoints.saveResult(mediaId, result, AnalysisMode.GENERAL);
        return result;
    }

    private List<AnalysisTask> sameContent(int count) {
        return IntStream.rangeClosed(1, count).mapToObj(id -> createTask((long) id, SAME_HASH, SHORT_GOAL)).toList();
    }

    private AnalysisTask createTask(Long mediaId, String hash, String goal) {
        hashes.put(mediaId, hash);
        return tasks.create(new AnalysisTaskMsg(mediaId, AnalysisTaskMsg.START_ANALYSIS, hash, goal, "GENERAL"), null);
    }

    private String status(String taskId) {
        return tasks.require(taskId).getStatus();
    }

    private long count(List<AnalysisTask> group, String expectedStatus) {
        return group.stream().filter(task -> expectedStatus.equals(status(task.getTaskId()))).count();
    }

    private void dispatchTogether(List<AnalysisTask> group) throws Exception {
        var gate = new CountDownLatch(1);
        try (var callers = Executors.newFixedThreadPool(group.size())) {
            List<Future<?>> submissions = group.stream().<Future<?>>map(task -> callers.submit(() -> {
                gate.await();
                recovery().dispatch(task);
                return null;
            })).toList();
            gate.countDown();
            for (var submission : submissions) submission.get(10, TimeUnit.SECONDS);
        }
    }

    private void drain(List<AnalysisTask> group) throws InterruptedException {
        await(() -> {
            recovery().dispatchPending();
            return count(group, AnalysisTask.SUCCESS) == group.size();
        });
    }

    private static void await(BooleanSupplier ready) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(12);
        while (System.nanoTime() < deadline) {
            if (ready.getAsBoolean()) return;
            Thread.sleep(25);
        }
        fail("state transition timed out");
    }
}
