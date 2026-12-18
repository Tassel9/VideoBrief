package com.example.server.service;

import com.example.server.consumer.VideoAnalysisConsumer;
import com.example.server.dto.*;
import com.example.server.entity.AnalysisTask;
import com.example.server.utils.AnalysisTaskKeys;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessResourceFailureException;
import java.time.LocalDateTime;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

class VideoAnalysisConsumerReliabilityTest extends AnalysisTaskTestSupport {
    @Test
    void interruptedQuotaDispatchRecoversWithTheSameTaskIdentity() throws Exception {
        for (int call = 0; call < 48; call++) {
            modelQuota.acquire(ModelPriorityLimiter.Priority.BACKGROUND, 1000);
        }
        var limited = assertThrows(ModelPriorityLimiter.Limited.class,
                () -> modelQuota.acquire(ModelPriorityLimiter.Priority.BACKGROUND, 1000));
        AnalysisTask task = create();
        assertTrue(tasks.claim(task));
        assertTrue(tasks.startAttempt(task));
        tasks.deferForQuota(task, limited);

        quotaClock.set(TimeUnit.MINUTES.toNanos(1));
        doThrow(new ProcessCrash()).doNothing().when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        assertThrows(ProcessCrash.class, () -> recovery().dispatchQuotaPending(LocalDateTime.now().plusSeconds(1)));
        assertEquals(AnalysisTask.PENDING, tasks.require(task.getTaskId()).getStatus());
        assertEquals(1, tasks.require(task.getTaskId()).getDispatchCount());

        var restarted = recovery();
        restarted.recoverBeforeConsumerStarts();
        restarted.dispatchQuotaPending();
        verify(mq, times(1)).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        jdbc.update("UPDATE analysis_tasks SET next_dispatch_at=? WHERE task_id=?",
                LocalDateTime.now().minusSeconds(1), task.getTaskId());
        restarted.dispatchPending();
        assertEquals(AnalysisTask.QUEUED, tasks.require(task.getTaskId()).getStatus());
        verify(mq, times(2)).convertAndSend(eq("analysis"),
                argThat((AnalysisTaskMsg message) -> task.getTaskId().equals(message.getTaskId())));

        var restartedConsumer = consumer();
        restartedConsumer.onMessage(delivery(task, 0));
        restartedConsumer.onMessage(delivery(task, 1));
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
        assertEquals(1, modelCalls.get());
    }

    @Test
    void modelQuotaWaitPersistsAndOnlyTheQuotaSchedulerCanReleaseIt() throws Exception {
        for (int call = 0; call < 48; call++) {
            modelQuota.acquire(ModelPriorityLimiter.Priority.BACKGROUND, 1000);
        }
        quotaClock.set(TimeUnit.SECONDS.toNanos(55));
        doAnswer(invocation -> {
            modelQuota.acquire(ModelPriorityLimiter.Priority.BACKGROUND, 1000);
            checkpointResult.set(result("恢复后的分析"));
            return null;
        }).when(ai).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
        AnalysisTask task = create();
        VideoAnalysisConsumer consumer = consumer();
        consumer.onMessage(delivery(task, 0));
        AnalysisTask waiting = tasks.require(task.getTaskId());
        assertEquals(1000L, waiting.getQuotaTokenEstimate());
        assertEquals(0, waiting.getExecuteCount());
        consumer.onMessage(delivery(waiting, 1));
        verify(ai, times(1)).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);

        var scheduler = recovery();
        var now = java.time.LocalDateTime.now().plusSeconds(1);
        scheduler.dispatchPending();
        scheduler.dispatchQuotaPending(now);
        verifyNoInteractions(mq);

        quotaClock.set(TimeUnit.MINUTES.toNanos(1));
        scheduler.dispatchQuotaPending(now.plusSeconds(5));
        verify(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        consumer.onMessage(delivery(waiting, 0));
        AnalysisTask completed = tasks.require(task.getTaskId());
        assertEquals(AnalysisTask.SUCCESS, completed.getStatus());
        assertNull(completed.getQuotaTokenEstimate());
        assertEquals(1, completed.getExecuteCount());
    }

    @Test
    void quotaDefersWithoutSpendingExecutionAttemptsAndResumesAfterDispatch() throws Exception {
        AnalysisTask task = create();
        doThrow(new ModelPriorityLimiter.Limited()).when(ai).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
        VideoAnalysisConsumer consumer = consumer();
        consumer.onMessage(delivery(task, 2));
        AnalysisTask deferred = tasks.require(task.getTaskId());
        assertEquals(AnalysisTask.PENDING, deferred.getStatus());
        assertEquals(0, deferred.getExecuteCount());
        assertEquals(0, deferred.getDispatchCount());
        assertTrue(mapper.due(java.time.LocalDateTime.now()).isEmpty());
        consumer.onMessage(delivery(task, 2));
        verify(ai, times(1)).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
        jdbc.update("UPDATE analysis_tasks SET next_dispatch_at=? WHERE task_id=?",
                java.time.LocalDateTime.now().minusSeconds(1), task.getTaskId());
        recovery().dispatchPending();
        assertEquals(AnalysisTask.QUEUED, tasks.require(task.getTaskId()).getStatus());
        normalAnalysis();
        consumer.onMessage(delivery(task, 0));
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
        assertEquals(1, tasks.require(task.getTaskId()).getExecuteCount());
    }

    @Test
    void duplicateDeliveryAfterSuccessDoesNotRunTheModelAgain() throws Exception {
        AnalysisTask task = create();
        VideoAnalysisConsumer consumer = consumer();
        consumer.onMessage(delivery(task, 0));
        consumer.onMessage(delivery(task, 1));
        assertEquals(1, modelCalls.get());
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
        assertEquals(1, tasks.require(task.getTaskId()).getExecuteCount());
    }

    @Test
    void interruptedExecutionCanResumeAfterProcessRestart() throws Exception {
        AnalysisTask task = create();
        doThrow(new ProcessCrash()).when(ai).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
        assertThrows(ProcessCrash.class, () -> consumer().onMessage(delivery(task, 0)));
        assertEquals(AnalysisTask.RUNNING, tasks.require(task.getTaskId()).getStatus());
        recovery().recoverBeforeConsumerStarts();
        normalAnalysis();
        consumer().onMessage(delivery(task, 0));
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
        assertEquals(2, tasks.require(task.getTaskId()).getExecuteCount());
    }

    @Test
    void crashAfterResultPersistenceBeforeAcknowledgementReusesCheckpoint() throws Exception {
        AnalysisTask task = create();
        AnalysisTaskService interrupted = spy(new AnalysisTaskService(mapper, checkpoints, json));
        doThrow(new ProcessCrash()).when(interrupted).succeed(any(), any());
        assertThrows(ProcessCrash.class, () -> consumer(interrupted).onMessage(delivery(task, 0)));
        assertEquals(1, modelCalls.get());
        recovery().recoverBeforeConsumerStarts();
        consumer().onMessage(delivery(task, 0));
        assertEquals(1, modelCalls.get());
        assertEquals(1, tasks.require(task.getTaskId()).getExecuteCount());
        assertEquals("本次结果", tasks.result(tasks.require(task.getTaskId())).result().title());
    }

    @Test
    void oldResultCannotCompleteARevisionInterruptedBeforeApplyingItsChanges() throws Exception {
        AnalysisTask task = revision();
        checkpointResult.set(result("旧结果"));
        AtomicBoolean applied = new AtomicBoolean();
        when(checkpoints.beginStagedRevision(7L, GOAL, AnalysisMode.GENERAL))
                .thenThrow(new ProcessCrash()).thenAnswer(i -> {
                    if (!applied.getAndSet(true)) checkpointResult.set(null);
                    return true;
                });
        assertThrows(ProcessCrash.class, () -> consumer().onMessage(delivery(task, 0)));
        recovery().recoverBeforeConsumerStarts();
        consumer().onMessage(delivery(task, 0));
        assertEquals(1, modelCalls.get());
        assertEquals("本次结果", tasks.result(tasks.require(task.getTaskId())).result().title());
    }

    @Test
    void failureToPersistRetryStateDoesNotMakeRunningAnUnrecoverableState() throws Exception {
        AnalysisTask task = create();
        AnalysisTaskService unavailable = spy(new AnalysisTaskService(mapper, checkpoints, json));
        doThrow(new DataAccessResourceFailureException("数据库暂不可用"))
                .when(unavailable).retry(any(AnalysisTask.class), any());
        doThrow(new IllegalStateException("临时网络故障")).when(ai).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
        assertThrows(DataAccessResourceFailureException.class,
                () -> consumer(unavailable).onMessage(delivery(task, 0)));
        assertEquals(AnalysisTask.RUNNING, tasks.require(task.getTaskId()).getStatus());
        normalAnalysis();
        // Live repair uses the version of the failed write; it never steals a RUNNING task.
        recovery(unavailable).confirmTerminalStates();
        assertEquals(AnalysisTask.PENDING, tasks.require(task.getTaskId()).getStatus());
        consumer().onMessage(delivery(task, 1));
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
        assertEquals(2, tasks.require(task.getTaskId()).getExecuteCount());
    }

    @Test
    void finalStateWriteFailureDoesNotConvertACompletedResultIntoBusinessFailure() throws Exception {
        AnalysisTask task = create();
        var commands = spy(mapper);
        doThrow(new DataAccessResourceFailureException("数据库暂不可用"))
                .doAnswer(i -> mapper.finish(i.getArgument(0), i.getArgument(1), i.getArgument(2), i.getArgument(3)))
                .when(commands).finish(eq(task.getTaskId()), eq(AnalysisTask.SUCCESS), anyString(), isNull());
        var consumer = consumer(transactionalTasks(commands));
        assertThrows(IllegalStateException.class, () -> consumer.onMessage(delivery(task, 2)));
        assertEquals(AnalysisTask.RUNNING, tasks.require(task.getTaskId()).getStatus());
        verify(failures, never()).record(any(), anyLong(), any());
        consumer.onMessage(delivery(task, 2));
        assertEquals(1, modelCalls.get());
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
    }

    @Test
    void duplicateContentYieldsTheConsumerAndReusesTheFinishedResult() throws Exception {
        AnalysisTask task = create();
        AnalysisTask follower = tasks.create(new AnalysisTaskMsg(8L, AnalysisTaskMsg.START_ANALYSIS,
                task.getContentHash(), GOAL, "GENERAL"), null);
        String completedKey = AnalysisTaskKeys.completed(reuse.contentScope(task.getContentHash()), task.getGoalDigest());
        var publishedTaskId = new java.util.concurrent.atomic.AtomicReference<String>();
        var reuseCache = redis.opsForValue();
        when(reuseCache.get(completedKey)).thenAnswer(i -> publishedTaskId.get());
        doAnswer(i -> {
            publishedTaskId.set(i.getArgument(1));
            return null;
        }).when(reuseCache).set(eq(completedKey), anyString(), any(java.time.Duration.class));

        var started = new CountDownLatch(1);
        var complete = new CountDownLatch(1);
        doAnswer(i -> {
            started.countDown();
            assertTrue(complete.await(5, TimeUnit.SECONDS));
            modelCalls.incrementAndGet();
            checkpointResult.set(result("领跑结果"));
            return null;
        }).when(ai).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
        when(checkpoints.loadResult(8L, GOAL, AnalysisMode.GENERAL)).thenReturn(null);
        when(ai.reuseResult(eq(8L), eq(7L), any(), eq(AnalysisMode.GENERAL))).thenAnswer(i -> {
            when(checkpoints.loadResult(8L, GOAL, AnalysisMode.GENERAL)).thenReturn(i.getArgument(2));
            return true;
        });

        try (var pool = Executors.newSingleThreadExecutor()) {
            var leader = pool.submit(() -> { consumer().onMessage(delivery(task, 0)); return null; });
            try {
                assertTrue(started.await(5, TimeUnit.SECONDS));
                consumer().onMessage(delivery(follower, 2));
                assertEquals(AnalysisTask.WAITING_REUSE, tasks.require(follower.getTaskId()).getStatus());
                assertFalse(leader.isDone());
                assertEquals(0, tasks.require(follower.getTaskId()).getExecuteCount());
                recovery().dispatchPending();
                verifyNoInteractions(mq);
                consumer().onMessage(delivery(follower, 2));
            } finally {
                complete.countDown();
            }
            leader.get(5, TimeUnit.SECONDS);
        }

        recovery().dispatchPending();
        verify(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        consumer().onMessage(delivery(follower, 0));
        var finished = tasks.require(follower.getTaskId());
        assertEquals(AnalysisTask.SUCCESS, finished.getStatus());
        assertEquals(0, finished.getExecuteCount());
        assertEquals("领跑结果", tasks.result(finished).result().title());
        assertEquals(1, modelCalls.get());
    }

    @Test
    void contextContentionRefundsTheAttemptAndResumesWhenItsReservationEnds() throws Exception {
        AnalysisTask task = create();
        String contextKey = AnalysisTaskKeys.contextOwner(reuse.contentScope(task.getContentHash()));
        doAnswer(i -> {
            try (var reservation = reuse.reserve(contextKey)) {
                checkpointResult.set(result("已生成"));
                return null;
            }
        }).when(ai).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);

        try (var reservation = reuse.reserve(contextKey)) {
            consumer().onMessage(delivery(task, 2));
            assertEquals(AnalysisTask.WAITING_REUSE, tasks.require(task.getTaskId()).getStatus());
            assertEquals(0, tasks.require(task.getTaskId()).getExecuteCount());
            recovery().dispatchPending();
            verifyNoInteractions(mq);
        }

        recovery().dispatchPending();
        assertEquals(AnalysisTask.QUEUED, tasks.require(task.getTaskId()).getStatus());
        consumer().onMessage(delivery(task, 0));
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
        assertEquals(1, tasks.require(task.getTaskId()).getExecuteCount());
    }

    @Test
    void concurrentDuplicateDoesNotStartASecondExecutionOrAcknowledgeAnUnfinishedTask() throws Exception {
        AnalysisTask task = create();
        CountDownLatch started = new CountDownLatch(1);
        CountDownLatch finish = new CountDownLatch(1);
        doAnswer(i -> {
            started.countDown();
            assertTrue(finish.await(5, TimeUnit.SECONDS));
            modelCalls.incrementAndGet();
            checkpointResult.set(result("本次结果"));
            return null;
        }).when(ai).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
        VideoAnalysisConsumer consumer = consumer();
        try (ExecutorService pool = Executors.newSingleThreadExecutor()) {
            Future<?> original = pool.submit(() -> {
                try { consumer.onMessage(delivery(task, 0)); }
                catch (Exception e) { throw new RuntimeException(e); }
            });
            try {
                assertTrue(started.await(5, TimeUnit.SECONDS));
                assertThrows(IllegalStateException.class, () -> consumer.onMessage(delivery(task, 1)));
                // An independent listener bypasses the in-memory latch and competes through SQL.
                consumer(transactionalTasks(mapper)).onMessage(delivery(task, 1));
                verify(ai, times(1)).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
            } finally { finish.countDown(); }
            original.get(5, TimeUnit.SECONDS);
        }
        assertEquals(1, modelCalls.get());
    }

    @Test
    void synchronousConsumerTimeoutIsConfiguredAndValidated() {
        DefaultMQPushConsumer client = new DefaultMQPushConsumer("test");
        consumer().prepareStart(client);
        assertEquals(20, client.getConsumeTimeout());
        assertEquals(4, client.getConsumeThreadMin());
        assertEquals(4, client.getConsumeThreadMax());
        assertThrows(IllegalArgumentException.class, () -> new VideoAnalysisConsumer(ai, reuse, redis,
                checkpoints, mq, failures, media, events, "dead", tasks, json, 15, 900_000, 4));
    }
}
