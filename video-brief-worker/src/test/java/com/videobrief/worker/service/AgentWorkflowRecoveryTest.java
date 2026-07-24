package com.videobrief.worker.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.AgentRun;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AiRateLimitProperties;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.RedisTokenBucket;
import com.videobrief.service.OutboxService;
import com.videobrief.service.mapper.*;
import com.videobrief.worker.agent.AgentModels;
import com.videobrief.worker.agent.AgentWorkflowValidator;
import com.videobrief.worker.agent.ArtifactAssembler;
import com.videobrief.worker.provider.AgentModelProvider;
import com.videobrief.worker.lease.FencedWriteExecutor;
import com.videobrief.worker.lease.LeaseHeartbeatService;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.core.task.support.TaskExecutorAdapter;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.Executor;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class AgentWorkflowRecoveryTest {

    @Test
    @SuppressWarnings("unchecked")
    void replansOnlyRejectedStepAndKeepsAcceptedOutput() {
        ObjectMapper objectMapper = new ObjectMapper();
        AnalysisProperties properties = new AnalysisProperties();
        AgentRunMapper runMapper = mock(AgentRunMapper.class);
        AgentStepMapper stepMapper = mock(AgentStepMapper.class);
        VideoContextSegmentMapper contextMapper = mock(VideoContextSegmentMapper.class);
        StructuredArtifactMapper artifactMapper = mock(StructuredArtifactMapper.class);
        VideoSummaryMapper summaryMapper = mock(VideoSummaryMapper.class);
        CheckpointService checkpoints = mock(CheckpointService.class);
        when(checkpoints.load(anyString(), anyLong(), anyString(), anyString(), anyString(), any(Class.class)))
                .thenReturn(Optional.empty());

        AgentRun run = run();
        when(runMapper.selectById(44L)).thenReturn(run);
        when(runMapper.claimLease(eq(44L), anyString(), any(LocalDateTime.class), any(LocalDateTime.class)))
                .thenAnswer(invocation -> {
                    run.setLeaseOwner(invocation.getArgument(1));
                    run.setVersion(1);
                    run.setStatus("PROCESSING");
                    return 1;
                });
        when(runMapper.updatePhaseFenced(anyLong(), anyString(), anyInt(), anyString(), anyString(),
                anyInt(), anyString(), nullable(String.class))).thenReturn(1);
        when(runMapper.finishFenced(anyLong(), anyString(), anyInt(), anyString(), anyString(), anyInt(),
                anyInt(), anyInt(), anyInt(), anyString(), anyString(), nullable(String.class))).thenReturn(1);
        when(contextMapper.selectByFileId(7L)).thenReturn(List.of(context()));

        AgentModels.AnalysisPlan plan = new AgentModels.AnalysisPlan(List.of(
                new AgentModels.PlannedStep("summary", "SUMMARY", List.of(), "summarize"),
                new AgentModels.PlannedStep("points", "KEY_POINTS", List.of(), "extract points")));
        AgentModelProvider provider = mock(AgentModelProvider.class);
        when(provider.providerName()).thenReturn("mock");
        when(provider.modelName()).thenReturn("mock-agent-v2");
        when(provider.plan(anyString(), anyList(), anyList())).thenReturn(plan);
        when(provider.replan(anyString(), any(), any(), anyList())).thenReturn(
                new AgentModels.AnalysisPlan(List.of(plan.steps().get(1))));
        when(provider.critique(anyString(), anyList(), anyList()))
                .thenReturn(new AgentModels.Critique("REVISE", List.of("points need revision"), List.of("points")))
                .thenReturn(new AgentModels.Critique("PASS", List.of(), List.of()));

        AtomicInteger summaryCalls = new AtomicInteger();
        AtomicInteger pointCalls = new AtomicInteger();
        when(provider.execute(any(), anyString(), anyList(), anyList())).thenAnswer(invocation -> {
            AgentModels.PlannedStep step = invocation.getArgument(0);
            if (step.stepKey().equals("summary")) summaryCalls.incrementAndGet();
            else pointCalls.incrementAndGet();
            return output(step);
        });

        RedisTokenBucket bucket = mock(RedisTokenBucket.class);
        when(bucket.tryAcquire(anyString(), anyInt(), anyDouble()))
                .thenReturn(new RedisTokenBucket.TokenDecision(true, 10, 0, null));
        ModelInvocationMapper invocationMapper = mock(ModelInvocationMapper.class);
        AiRateLimitProperties rate = new AiRateLimitProperties();
        AiCallExecutor calls = new AiCallExecutor(bucket, rate, new FullJitterBackoff(rate),
                invocationMapper, objectMapper);
        FencedWriteExecutor fenced = mock(FencedWriteExecutor.class);
        doAnswer(invocation -> {
            invocation.<Runnable>getArgument(1).run();
            return null;
        }).when(fenced).write(any(), any(Runnable.class));
        calls.setFencedWriteExecutorForTests(fenced);
        LeaseHeartbeatService heartbeat = mock(LeaseHeartbeatService.class);
        when(heartbeat.start(any())).thenReturn(mock(LeaseHeartbeatService.LeaseHandle.class));
        Executor direct = Runnable::run;
        AgentWorkflowService service = new AgentWorkflowService(
                runMapper, stepMapper, contextMapper, artifactMapper, summaryMapper, provider,
                new AgentWorkflowValidator(properties, objectMapper), new ArtifactAssembler(),
                checkpoints, calls, properties, objectMapper,
                new TaskExecutorAdapter(direct), heartbeat, fenced,
                mock(OutboxService.class), mock(TransactionTemplate.class));

        service.execute(44L, "CREATE");

        assertEquals(1, summaryCalls.get());
        assertEquals(2, pointCalls.get());
        verify(runMapper).finishFenced(eq(44L), anyString(), eq(1), eq("SUCCESS"), eq("DONE"),
                eq(100), eq(1), anyInt(), anyInt(), eq("PASS"), anyString(), isNull());
    }

    private AgentRun run() {
        AgentRun run = new AgentRun();
        run.setId(44L);
        run.setFileId(7L);
        run.setUserVideoId(8L);
        run.setRequestUserId(9L);
        run.setGoal("brief the video");
        run.setGoalHash("goal-hash");
        run.setArtifactTypes("[\"SUMMARY\",\"KEY_POINTS\"]");
        run.setProgress(0);
        run.setMaxReplans(2);
        return run;
    }

    private VideoContextSegment context() {
        VideoContextSegment context = new VideoContextSegment();
        context.setFileId(7L);
        context.setSegmentIndex(0);
        context.setStartMs(0L);
        context.setEndMs(30_000L);
        context.setTranscript("hello");
        context.setEvidenceIds("[\"asr:7:0\"]");
        context.setContextHash("context-hash");
        return context;
    }

    private AgentModels.StepOutput output(AgentModels.PlannedStep step) {
        List<AgentModels.ArtifactItem> items = step.stepType().equals("SUMMARY") ? List.of()
                : List.of(new AgentModels.ArtifactItem("point", "grounded point", 0L, 1_000L,
                List.of("asr:7:0")));
        return new AgentModels.StepOutput(step.stepKey(), step.stepType(), "grounded narrative",
                items, List.of("asr:7:0"));
    }
}
