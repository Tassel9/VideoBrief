package com.example.server.service;

import com.example.server.dto.*;
import com.example.server.entity.AnalysisTask;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DuplicateKeyException;
import java.time.LocalDateTime;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class AnalysisTaskPersistenceTest extends AnalysisTaskTestSupport {
    @Test
    void databasePreventsTwoActiveTasksButAllowsANewRevisionAfterCompletion() {
        AnalysisTask first = create();
        assertThrows(DuplicateKeyException.class, this::revision);
        tasks.claim(first);
        tasks.succeed(first, result("旧结果"));
        AnalysisTask next = revision();
        assertNotEquals(first.getTaskId(), next.getTaskId());
        assertEquals(next.getTaskId(), tasks.latest(7L, GOAL, AnalysisMode.GENERAL).getTaskId());
        assertEquals("旧结果", tasks.result(tasks.require(first.getTaskId())).result().title());
    }

    @Test
    void producerCannotOverwriteRunningOrSuccessfulConsumerState() {
        AnalysisTask task = create();
        tasks.claim(task);
        assertEquals(0, mapper.queued(task.getTaskId(), 0, 1));
        tasks.succeed(task, result("结果"));
        assertEquals(0, mapper.queued(task.getTaskId(), 0, 1));
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
    }

    @Test
    void restartMakesInterruptedWorkDispatchableWithoutResettingExecutionBudget() {
        AnalysisTask task = create();
        tasks.claim(task);
        tasks.startAttempt(task);
        tasks.retry(task, new IllegalStateException("网络失败"));
        assertEquals(1, mapper.recoverInterrupted());
        AnalysisTask restored = tasks.require(task.getTaskId());
        assertEquals(AnalysisTask.PENDING, restored.getStatus());
        assertEquals(1, restored.getExecuteCount());
        assertEquals(task.getTaskId(), mapper.due(LocalDateTime.now().plusSeconds(1)).getFirst().getTaskId());
    }

    @Test
    void businessExecutionCountRemainsBoundedAcrossRestarts() {
        AnalysisTask task = create();
        for (int i = 0; i < 3; i++) {
            tasks.claim(task);
            assertTrue(tasks.startAttempt(task));
            mapper.recoverInterrupted();
            task = tasks.require(task.getTaskId());
        }
        tasks.claim(task);
        assertFalse(tasks.startAttempt(task));
        assertEquals(3, tasks.require(task.getTaskId()).getExecuteCount());
    }

    @Test
    void finalResultAndRevisionCleanupRollBackTogether() {
        AnalysisTask task = revision();
        tasks.claim(task);
        doThrow(new IllegalStateException("数据库故障"))
                .when(checkpoints).completeStagedRevision(7L, GOAL, AnalysisMode.GENERAL);
        assertThrows(IllegalStateException.class, () -> tasks.succeed(task, result("新结果")));
        AnalysisTask persisted = tasks.require(task.getTaskId());
        assertEquals(AnalysisTask.RUNNING, persisted.getStatus());
        assertNull(persisted.getResultJson());
        assertNotNull(persisted.getActiveKey());
    }

    @Test
    void dispatchReservationAvoidsConcurrentResends() {
        AnalysisTask task = create();
        LocalDateTime now = LocalDateTime.now().plusSeconds(1);
        assertEquals(1, mapper.reserveDispatch(task.getTaskId(), 0, 0, now, now.plusSeconds(30), 5));
        assertEquals(0, mapper.reserveDispatch(task.getTaskId(), 0, 0, now, now.plusSeconds(30), 5));
        assertEquals(1, tasks.require(task.getTaskId()).getDispatchCount());
    }

    @Test
    void errorDescriptionsAreBoundedAndRedactCredentials() {
        String error = AnalysisTaskService.errorMessage(new IllegalStateException("包装", new RuntimeException(
                "Authorization: Bearer abcdefghijklmnopqrstuvwxyz token=secret12345678 sk-abcdefghijklmnopqrstuv")));
        assertFalse(error.contains("abcdefghijklmnopqrstuvwxyz"));
        assertFalse(error.contains("secret12345678"));
        assertFalse(error.contains("sk-abcdefghijklmnopqrstuv"));
        assertTrue(AnalysisTaskService.errorMessage(new RuntimeException("x".repeat(2000))).length() <= 1000);
    }
}
