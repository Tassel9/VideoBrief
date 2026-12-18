package com.example.server.service;

import com.example.server.consumer.VideoAnalysisConsumer;
import com.example.server.dto.*;
import com.example.server.entity.AnalysisTask;
import com.example.server.mapper.AnalysisTaskMapper;
import com.example.server.mapper.AgentCheckpointMapper;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.ibatis.session.Configuration;
import org.apache.rocketmq.common.message.MessageExt;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.h2.jdbcx.JdbcDataSource;
import org.junit.jupiter.api.BeforeEach;
import org.mybatis.spring.SqlSessionFactoryBean;
import org.mybatis.spring.SqlSessionTemplate;
import org.springframework.aop.framework.ProxyFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.annotation.AnnotationTransactionAttributeSource;
import org.springframework.transaction.interceptor.TransactionInterceptor;

import javax.sql.DataSource;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

abstract class AnalysisTaskTestSupport {
    AnalysisTaskMapper mapper;
    AgentCheckpointMapper checkpointMapper;
    AnalysisTaskService tasks;
    JdbcTemplate jdbc;
    ObjectMapper json = new ObjectMapper().findAndRegisterModules();
    AgentCheckpointService checkpoints = mock(AgentCheckpointService.class);
    AiService ai = mock(AiService.class);
    MediaService media = mock(MediaService.class);
    AnalysisReuseService reuse = new AnalysisReuseService("v1");
    StringRedisTemplate redis = mock(StringRedisTemplate.class);
    RocketMQTemplate mq = mock(RocketMQTemplate.class);
    FailedAnalysisTaskService failures = mock(FailedAnalysisTaskService.class);
    TaskEventService events = mock(TaskEventService.class);
    AtomicReference<AgentState> checkpointResult = new AtomicReference<>();
    AtomicInteger modelCalls = new AtomicInteger();
    AtomicLong quotaClock = new AtomicLong();
    ModelPriorityLimiter modelQuota = new ModelPriorityLimiter(60, 120000, .8, .75, 2048, quotaClock::get);
    static final String GOAL = "总结视频";

    @BeforeEach
    void databaseAndConsumerDependencies() throws Exception {
        JdbcDataSource data = new JdbcDataSource();
        data.setURL("jdbc:h2:mem:" + UUID.randomUUID() + ";MODE=MySQL;DB_CLOSE_DELAY=-1;DATABASE_TO_LOWER=TRUE");
        jdbc = new JdbcTemplate(data);
        for (String file : List.of("V1__create_core_tables.sql", "V4__create_analysis_tasks.sql",
                "V5__analysis_execution_version.sql", "V6__analysis_task_quota_wait.sql",
                "V7__analysis_reuse_wait.sql")) {
            String migration = Files.readString(Path.of("src/main/resources/db/migration", file))
                    .replaceAll("(?i)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci", "");
            for (String sql : migration.split(";")) if (!sql.isBlank()) jdbc.execute(sql);
        }
        initializeMappers(data);
        when(media.exists(anyLong())).thenReturn(true);
        @SuppressWarnings("unchecked") ValueOperations<String,String> values = mock(ValueOperations.class);
        when(redis.opsForValue()).thenReturn(values);
        when(checkpoints.loadResult(anyLong(), anyString(), any(AnalysisMode.class))).thenAnswer(i -> checkpointResult.get());
        normalAnalysis();
    }

    void initializeMappers(DataSource data) throws Exception {
        jdbc = new JdbcTemplate(data);
        Configuration config = new Configuration();
        config.setMapUnderscoreToCamelCase(true);
        config.addMapper(AnalysisTaskMapper.class);
        config.addMapper(AgentCheckpointMapper.class);
        SqlSessionFactoryBean factory = new SqlSessionFactoryBean();
        factory.setDataSource(data);
        factory.setConfiguration(config);
        var session = new SqlSessionTemplate(factory.getObject());
        mapper = session.getMapper(AnalysisTaskMapper.class);
        checkpointMapper = session.getMapper(AgentCheckpointMapper.class);
        tasks = transactionalTasks(mapper);
    }

    AnalysisTaskService transactionalTasks(AnalysisTaskMapper commands) {
        return transactional(new AnalysisTaskService(commands, checkpoints, json));
    }

    @SuppressWarnings("unchecked")
    <T> T transactional(T target) {
        ProxyFactory proxy = new ProxyFactory(target);
        proxy.addAdvice(new TransactionInterceptor(new DataSourceTransactionManager(jdbc.getDataSource()), new AnnotationTransactionAttributeSource()));
        return (T) proxy.getProxy();
    }

    AnalysisTaskRecoveryService recovery(AnalysisTaskService service) {
        return new AnalysisTaskRecoveryService(mapper, mq, "analysis", 5, 30, 600, events, service, modelQuota, reuse, 4, 800);
    }

    void normalAnalysis() {
        doAnswer(i -> {
            if (checkpointResult.get() == null) {
                modelCalls.incrementAndGet();
                checkpointResult.set(result("本次结果"));
            }
            return null;
        }).when(ai).asyncAnalyze(anyLong(), anyString(), any(AnalysisMode.class));
    }

    AnalysisTask create() {
        return tasks.create(new AnalysisTaskMsg(7L, AnalysisTaskMsg.START_ANALYSIS,
                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", GOAL, "GENERAL"), null);
    }

    AnalysisTask revision() {
        AgentFeedback feedback = new AgentFeedback(7L, GOAL, "GENERAL", null, null, null,
                null, List.of("重新核验"), null, null, null);
        return tasks.create(new AnalysisTaskMsg(7L, AnalysisTaskMsg.REVISE_ANALYSIS,
                "media-7", GOAL, "GENERAL"), feedback);
    }

    VideoAnalysisConsumer consumer() { return consumer(tasks); }
    VideoAnalysisConsumer consumer(AnalysisTaskService service) {
        return new VideoAnalysisConsumer(ai, reuse, redis, checkpoints, mq, failures, media,
                events, "analysis-dead", service, json, 20, 900_000, 4);
    }

    MessageExt delivery(AnalysisTask task, int reconsumes) throws Exception {
        MessageExt delivery = new MessageExt();
        delivery.setMsgId(UUID.randomUUID().toString());
        delivery.setBody(json.writeValueAsBytes(task.toMessage()));
        delivery.setReconsumeTimes(reconsumes);
        return delivery;
    }

    AnalysisTaskRecoveryService recovery() {
        return recovery(tasks);
    }

    static AgentState result(String title) {
        return new AgentState(GOAL, new AgentState.AgentPlan(GOAL, List.of("总结")),
                new AnalysisResult(title, List.of("结论"), List.of(), List.of(), List.of()),
                new AgentState.CriticResult(true, List.of(), List.of(), List.of(), List.of()), 1);
    }

    static class ProcessCrash extends Error { }
}
