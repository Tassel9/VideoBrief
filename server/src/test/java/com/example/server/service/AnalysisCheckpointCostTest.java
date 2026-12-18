package com.example.server.service;

import com.example.server.dto.AgentState;
import com.example.server.dto.AnalysisMode;
import com.example.server.dto.AnalysisResult;
import com.example.server.dto.AnalysisTaskMsg;
import com.example.server.dto.TaskStage;
import com.example.server.dto.VideoContext;
import com.example.server.repository.AgentCheckpointRepository;
import com.example.server.utils.DeepSeekUtils;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.core.HashOperations;
import org.springframework.data.redis.core.SetOperations;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class AnalysisCheckpointCostTest extends AnalysisTaskTestSupport {
    @Test
    @SuppressWarnings("unchecked")
    void compareStartingOverWithRecoveringFromTheCommittedExecutorDraft() {
        when(redis.opsForHash()).thenReturn(mock(HashOperations.class));
        when(redis.opsForSet()).thenReturn(mock(SetOperations.class));
        var repo = transactional(new AgentCheckpointRepository(redis, json, checkpointMapper));
        var durable = new AgentCheckpointService(redis, json, repo, reuse);
        var telemetry = mock(AgentTelemetry.class);
        when(telemetry.currentUsage()).thenReturn(new AgentTelemetry.BudgetUsage(0, 0));
        var retrieval = mock(LongVideoContextService.class);
        var context = new VideoContext("same-video.mp4", GOAL, List.of(
                new VideoContext.VideoSegment(0, 1000, "本段介绍断点续跑", List.of(), List.of())));
        when(retrieval.selectRelevant(anyLong(), eq(context))).thenReturn(context);
        var model = mock(DeepSeekUtils.class);
        var calls = new ArrayList<String>();
        var output = new AnalysisResult("恢复测试", List.of("本段介绍断点续跑"), List.of(
                new AnalysisResult.Evidence(0, "ASR", "本段介绍断点续跑", "本段介绍断点续跑")), List.of(), List.of());
        var plan = new AgentState.AgentPlan(GOAL, List.of("总结"));
        when(model.plan(eq(context), eq(""))).thenAnswer(call -> {
            calls.add("Planner");
            Thread.sleep(120);
            return plan;
        });
        when(model.execute(eq(context), eq(plan), isNull(), eq(""))).thenAnswer(call -> {
            calls.add("Executor");
            Thread.sleep(180);
            return output;
        });
        when(model.critique(eq(context), eq(plan), eq(output), eq(""))).thenAnswer(call -> {
            calls.add("Critic");
            Thread.sleep(90);
            return new AgentState.CriticResult(true, List.of(), List.of(), List.of(), List.of());
        });
        var abortAfterDraft = new AtomicBoolean();
        doAnswer(call -> {
            if (abortAfterDraft.getAndSet(false)) throw new ProcessCrash();
            return null;
        }).when(events).publishAnalysis(anyLong(), eq(GOAL), eq(AnalysisMode.GENERAL),
                any(), eq(TaskStage.EXECUTOR_COMPLETED));

        for (boolean resume : List.of(false, true)) {
            long mediaId = resume ? 8L : 7L;
            var task = tasks.create(new AnalysisTaskMsg(mediaId, AnalysisTaskMsg.START_ANALYSIS,
                    "video-" + mediaId, GOAL, "GENERAL"), null);
            assertTrue(tasks.claim(task));
            assertTrue(tasks.startAttempt(task));
            var before = new AgentLoopService(model, retrieval, durable, telemetry,
                    new EvidenceVerificationService(), events, 1, 10_000, 50_000, 0);
            calls.clear();
            abortAfterDraft.set(true);
            try (var scope = tasks.bindWrites(task)) {
                assertThrows(ProcessCrash.class, () -> before.run(mediaId, context));
            }
            assertEquals(List.of("Planner", "Executor"), calls);
            assertNotNull(durable.loadCriticState(mediaId, GOAL));
            assertNull(durable.loadResult(mediaId, GOAL));

            recovery().recoverBeforeConsumerStarts();
            if (!resume) repo.deleteByMediaId(mediaId);
            var restarted = tasks.require(task.getTaskId());
            assertTrue(tasks.claim(restarted));
            assertTrue(tasks.startAttempt(restarted));
            var after = new AgentLoopService(model, retrieval, durable, telemetry,
                    new EvidenceVerificationService(), events, 1, 10_000, 50_000, 0);
            calls.clear();
            long start = System.nanoTime();
            try (var scope = tasks.bindWrites(restarted)) {
                var result = after.run(mediaId, context);
                assertEquals(output, result.result());
                assertTrue(result.critique().passed());
                tasks.succeed(restarted, result);
            }
            double elapsedMs = (System.nanoTime() - start) / 1e6;
            assertEquals(resume ? List.of("Critic") : List.of("Planner", "Executor", "Critic"), calls);
            assertEquals(2, tasks.require(task.getTaskId()).getExecuteCount());
            System.out.printf(Locale.ROOT, "RECOVERY_COST resume=%s modelCalls=%s recoveryMs=%.1f%n",
                    resume, calls, elapsedMs);
        }
    }
}
