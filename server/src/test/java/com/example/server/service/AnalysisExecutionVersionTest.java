package com.example.server.service;

import com.example.server.dto.TaskStage;
import com.example.server.entity.AnalysisTask;
import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.repository.AgentCheckpointRepository;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.core.HashOperations;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.concurrent.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class AnalysisExecutionVersionTest extends AnalysisTaskTestSupport {
    @Test
    void sixteenConcurrentDeliveriesWithSeparateSnapshotsClaimOneVersion() throws Exception {
        AnalysisTask task = create();
        int deliveries = 16;
        var ready = new CyclicBarrier(deliveries);
        var results = new ArrayList<Future<Boolean>>();
        try (var pool = Executors.newFixedThreadPool(deliveries)) {
            for (int i = 0; i < deliveries; i++) {
                results.add(pool.submit(() -> {
                    var snapshot = tasks.require(task.getTaskId());
                    ready.await(10, TimeUnit.SECONDS);
                    if (!tasks.claim(snapshot)) return false;
                    assertTrue(tasks.startAttempt(snapshot));
                    return true;
                }));
            }
            int winners = 0;
            for (var result : results) if (result.get(15, TimeUnit.SECONDS)) winners++;
            assertEquals(1, winners);
        }
        var running = tasks.require(task.getTaskId());
        assertEquals(1, running.getExecutionVersion());
        assertEquals(1, running.getExecuteCount());
    }

    @Test
    void recoveredWorkerRejectsStaleCheckpointSummaryAndTerminalWrites() {
        var repo = transactional(new AgentCheckpointRepository(redis, json, checkpointMapper));
        when(redis.opsForHash()).thenReturn(mock(HashOperations.class));
        var mediaMapper = mock(MediaFileMapper.class);
        var summaries = transactional(new MediaService(mediaMapper, redis, null, json, checkpoints, null, null, null));
        var file = new MediaFile();
        file.setId(7L);

        AnalysisTask old = create();
        assertTrue(tasks.claim(old));
        assertTrue(tasks.startAttempt(old));
        Runnable queuedCall;
        try (var scope = tasks.bindWrites(old)) {
            repo.writeStandalone(7L, "plan", "cache", "plan", TaskStage.PLAN_COMPLETED, "old");
            queuedCall = TaskExecutionScope.externalWorkGuard();
            queuedCall.run();
        }
        assertEquals(1, mapper.recoverInterrupted());
        AnalysisTask current = tasks.require(old.getTaskId());
        assertTrue(tasks.claim(current));
        assertTrue(current.getExecutionVersion() > old.getExecutionVersion());
        assertThrows(IllegalStateException.class, queuedCall::run);
        try (var scope = tasks.bindWrites(current)) {
            repo.writeStandalone(7L, "plan", "cache", "plan", TaskStage.PLAN_COMPLETED, "new");
            summaries.saveAnalysisSummary(file);
        }
        when(redis.opsForHash().get("cache", "plan")).thenReturn("\"old\"");
        try (var scope = tasks.bindWrites(current)) {
            assertEquals("new", repo.read(7L, "plan", "cache", "plan", String.class));
        }
        try (var scope = tasks.bindWrites(old)) {
            assertThrows(IllegalStateException.class, () ->
                    repo.writeStandalone(7L, "plan", "cache", "plan", TaskStage.FAILED, "late"));
            assertThrows(IllegalStateException.class, () -> repo.delete(7L, "plan", "cache"));
            assertThrows(IllegalStateException.class, () -> summaries.saveAnalysisSummary(file));
        }
        verify(mediaMapper, times(1)).updateById(file);
        assertEquals("\"new\"", checkpointMapper.findPayload(7L, "plan"));
        assertEquals("PLAN_COMPLETED", checkpointMapper.findStage(7L, "plan"));
        assertFalse(tasks.startAttempt(old));
        assertThrows(IllegalStateException.class, () -> tasks.retry(old, new RuntimeException("late")));
        assertThrows(IllegalStateException.class, () -> tasks.fail(old, new RuntimeException("late")));
        assertThrows(IllegalStateException.class, () -> tasks.succeed(old, result("late")));
        tasks.rememberSuccess(old, result("late"));
        recovery().confirmTerminalStates();
        assertNull(tasks.pendingCompletion(old.getTaskId()));
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM failed_analysis_tasks", Integer.class));
        assertEquals(AnalysisTask.RUNNING, tasks.require(current.getTaskId()).getStatus());
        tasks.succeed(current, result("current"));
        assertEquals("current", tasks.result(tasks.require(current.getTaskId())).result().title());
    }

    @Test
    void lateDispatchConfirmationCannotCancelQuotaDeferral() {
        AnalysisTask task = create();
        var now = LocalDateTime.now();
        assertEquals(1, mapper.reserveDispatch(task.getTaskId(), 0, 0, now, now.plusSeconds(30), 5));
        assertTrue(tasks.claim(task));
        assertTrue(tasks.startAttempt(task));
        tasks.deferForQuota(task, new ModelPriorityLimiter.Limited());
        assertEquals(0, mapper.queued(task.getTaskId(), 0, 1));
        assertEquals(0, mapper.dispatchError(task.getTaskId(), 0, 1, "late"));
        assertEquals(AnalysisTask.PENDING, tasks.require(task.getTaskId()).getStatus());
        assertTrue(mapper.due(now).isEmpty());
    }
}
