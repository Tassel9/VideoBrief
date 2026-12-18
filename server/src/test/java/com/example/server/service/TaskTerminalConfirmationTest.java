package com.example.server.service;

import com.example.server.entity.AnalysisTask;
import com.example.server.mapper.AnalysisTaskMapper;
import com.example.server.dto.*;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessResourceFailureException;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

class TaskTerminalConfirmationTest extends AnalysisTaskTestSupport {
    @Test void failureStatusWriteRollsBackTheAlreadyInsertedLedgerRecord() {
        AnalysisTask task=create(); tasks.claim(task);
        AnalysisTaskMapper unavailable=spy(mapper);
        doThrow(new DataAccessResourceFailureException("status write failed"))
                .when(unavailable).finish(eq(task.getTaskId()),eq(AnalysisTask.FAILED),isNull(),anyString());
        AnalysisTaskService service=transactionalTasks(unavailable);
        service.rememberFailure(task,new IllegalStateException("provider failed"));
        assertThrows(DataAccessResourceFailureException.class,
                ()->service.fail(task,new IllegalStateException("provider failed")));
        assertEquals(0,jdbc.queryForObject("SELECT COUNT(*) FROM failed_analysis_tasks",Integer.class));
        assertEquals(AnalysisTask.RUNNING,tasks.require(task.getTaskId()).getStatus());
        assertNotNull(service.pendingCompletion(task.getTaskId()));
        doAnswer(i->mapper.finish(i.getArgument(0),i.getArgument(1),i.getArgument(2),i.getArgument(3)))
                .when(unavailable).finish(eq(task.getTaskId()),eq(AnalysisTask.FAILED),isNull(),anyString());
        recovery(service).confirmTerminalStates();
        assertEquals(1,jdbc.queryForObject("SELECT COUNT(*) FROM failed_analysis_tasks",Integer.class));
        assertEquals(AnalysisTask.FAILED,tasks.require(task.getTaskId()).getStatus());
    }

    @Test void finalDeliverySuccessWriteFailureIsRepairedWithoutAnotherMqDelivery() throws Exception {
        AnalysisTask task=create();
        AnalysisTaskMapper unavailable=spy(mapper);
        doThrow(new DataAccessResourceFailureException("DB down"))
                .when(unavailable).finish(eq(task.getTaskId()),eq(AnalysisTask.SUCCESS),anyString(),isNull());
        AnalysisTaskService service=transactionalTasks(unavailable);
        assertThrows(IllegalStateException.class,()->consumer(service).onMessage(delivery(task,2)));
        assertEquals(AnalysisTask.RUNNING,tasks.require(task.getTaskId()).getStatus());
        assertNotNull(service.pendingCompletion(task.getTaskId()));
        doAnswer(i->mapper.finish(i.getArgument(0),i.getArgument(1),i.getArgument(2),i.getArgument(3)))
                .when(unavailable).finish(eq(task.getTaskId()),eq(AnalysisTask.SUCCESS),anyString(),isNull());
        recovery(service).confirmTerminalStates();
        assertEquals(AnalysisTask.SUCCESS,tasks.require(task.getTaskId()).getStatus());
        assertEquals(1,tasks.require(task.getTaskId()).getExecuteCount());
        assertEquals(1,modelCalls.get());
        verify(ai,times(1)).asyncAnalyze(7L,GOAL,AnalysisMode.GENERAL);
        assertNull(service.pendingCompletion(task.getTaskId()));
        verifyNoInteractions(mq);
    }

    @Test void finalDeliveryFailureRecordAndStatusAreRepairedAtomically() throws Exception {
        AnalysisTask task=create();
        AnalysisTaskMapper unavailable=spy(mapper);
        doThrow(new DataAccessResourceFailureException("DB down"))
                .when(unavailable).insertFailure(eq(task.getTaskId()),anyString(),anyString());
        AnalysisTaskService service=transactionalTasks(unavailable);
        doThrow(new IllegalStateException("provider failed")).when(ai).asyncAnalyze(7L,GOAL,AnalysisMode.GENERAL);
        assertThrows(DataAccessResourceFailureException.class,()->consumer(service).onMessage(delivery(task,2)));
        assertEquals(AnalysisTask.RUNNING,tasks.require(task.getTaskId()).getStatus());
        assertEquals(0,jdbc.queryForObject("SELECT COUNT(*) FROM failed_analysis_tasks",Integer.class));
        doAnswer(i->mapper.insertFailure(i.getArgument(0),i.getArgument(1),i.getArgument(2)))
                .when(unavailable).insertFailure(eq(task.getTaskId()),anyString(),anyString());
        recovery(service).confirmTerminalStates();
        recovery(service).confirmTerminalStates();
        assertEquals(AnalysisTask.FAILED,tasks.require(task.getTaskId()).getStatus());
        assertEquals(1,jdbc.queryForObject("SELECT COUNT(*) FROM failed_analysis_tasks",Integer.class));
        verify(ai,times(1)).asyncAnalyze(7L,GOAL,AnalysisMode.GENERAL);
        verifyNoInteractions(mq);
    }

    @Test void liveExecutionIsNeverFinalizedByTheScanner() {
        AnalysisTask task=create(); tasks.claim(task);
        tasks.rememberSuccess(task,result("known result"));
        assertTrue(tasks.tryEnter(task.getTaskId()));
        recovery().confirmTerminalStates();
        assertEquals(AnalysisTask.RUNNING,tasks.require(task.getTaskId()).getStatus());
        tasks.leave(task.getTaskId());
        recovery().confirmTerminalStates();
        assertEquals(AnalysisTask.SUCCESS,tasks.require(task.getTaskId()).getStatus());
        verifyNoInteractions(ai,mq);
    }

    @Test void rollbackDoesNotDiscardThePendingCompletion() {
        AnalysisTask task=revision(); tasks.claim(task);
        tasks.rememberSuccess(task,result("known result"));
        doThrow(new IllegalStateException("revision cleanup failed"))
                .when(checkpoints).completeStagedRevision(7L,GOAL,AnalysisMode.GENERAL);
        assertThrows(IllegalStateException.class,()->tasks.succeed(task,result("known result")));
        assertNotNull(tasks.pendingCompletion(task.getTaskId()));
        assertEquals(AnalysisTask.RUNNING,tasks.require(task.getTaskId()).getStatus());
        doNothing().when(checkpoints).completeStagedRevision(7L,GOAL,AnalysisMode.GENERAL);
        recovery().confirmTerminalStates();
        assertEquals(AnalysisTask.SUCCESS,tasks.require(task.getTaskId()).getStatus());
        assertNull(tasks.pendingCompletion(task.getTaskId()));
    }
}
