package com.example.server.service;

import com.example.server.dto.*;
import com.example.server.entity.AnalysisTask;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class AnalysisStatusServiceTest extends AnalysisTaskTestSupport {
    @Test
    void pendingRevisionDoesNotExposeOldCheckpointAsItsCompletedResult() {
        AnalysisTask revision = revision();
        checkpointResult.set(result("旧结果"));
        AnalysisStatusService status = new AnalysisStatusService(checkpoints, mock(AnalysisDispatchService.class), tasks);
        TaskStatus current = status.current(7L, GOAL, AnalysisMode.GENERAL);
        assertEquals(TaskStatus.State.QUEUED, current.state());
        assertEquals(revision.getTaskId(), current.taskId());
        assertNull(current.result());
    }

    @Test
    void finishedTaskReadsItsOwnResultEvenIfSharedCheckpointChanges() {
        AnalysisTask task = create(); tasks.claim(task);
        tasks.succeed(task, result("任务所属结果"));
        checkpointResult.set(result("另一次结果"));
        AnalysisStatusService status = new AnalysisStatusService(checkpoints, mock(AnalysisDispatchService.class), tasks);
        TaskStatus current = status.current(7L, GOAL, AnalysisMode.GENERAL);
        assertTrue(current.result().contains("任务所属结果"));
        assertFalse(current.result().contains("另一次结果"));
    }
}
