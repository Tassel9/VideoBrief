package com.example.server.service;

import com.example.server.dto.*;
import com.example.server.entity.*;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import java.time.LocalDateTime;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

class AnalysisTaskRecoveryTest extends AnalysisTaskTestSupport {
    @Test
    void startupRecoveryRunsBeforeTheConsumerBeanCanBeCreated() {
        AnalysisTask interrupted = create();
        tasks.claim(interrupted);
        tasks.startAttempt(interrupted);
        java.util.concurrent.atomic.AtomicBoolean consumerCreated = new java.util.concurrent.atomic.AtomicBoolean();
        try (var context = new org.springframework.context.annotation.AnnotationConfigApplicationContext()) {
            context.registerBean("analysisTaskRecoveryService", AnalysisTaskRecoveryService.class, () -> recovery());
            context.registerBean("ragSchemaInitializer", Object.class, Object::new);
            context.registerBean("videoAnalysisConsumer", com.example.server.consumer.VideoAnalysisConsumer.class, () -> {
                assertEquals(AnalysisTask.PENDING, tasks.require(interrupted.getTaskId()).getStatus());
                assertEquals(1, tasks.require(interrupted.getTaskId()).getExecuteCount());
                consumerCreated.set(true);
                return consumer();
            });
            context.refresh();
            assertTrue(consumerCreated.get());
        }
    }

    @Test
    void manualReplayUsesTheOriginalRevisionSnapshotInsteadOfALaterRevision() {
        AnalysisTask original = revision();
        assertTrue(tasks.claim(original));
        tasks.fail(original, new IllegalStateException("首次失败"));
        AgentFeedback changed = new AgentFeedback(7L, GOAL, "GENERAL", null, null, null,
                null, List.of("后来修订的要求"), null, null, null);
        AnalysisTask later = tasks.create(new AnalysisTaskMsg(7L, AnalysisTaskMsg.REVISE_ANALYSIS,
                "media-7", GOAL, "GENERAL"), changed);
        assertTrue(tasks.claim(later));
        tasks.fail(later, new IllegalStateException("后来失败"));
        var ledger = mock(com.example.server.mapper.FailedAnalysisTaskMapper.class);
        FailedAnalysisTask failure = new FailedAnalysisTask();
        failure.setId(1L); failure.setTaskId(original.getTaskId()); failure.setMediaId(7L);
        failure.setAction(AnalysisTaskMsg.REVISE_ANALYSIS); failure.setMode("GENERAL");
        failure.setContentHash("media-7"); failure.setUserGoal(GOAL); failure.setStatus("FAILED");
        when(ledger.selectById(1L)).thenReturn(failure);
        when(ledger.updateById(any(FailedAnalysisTask.class))).thenReturn(1);
        new FailedAnalysisTaskService(ledger, events, tasks, recovery()).replay(1L);
        AnalysisTask replay = tasks.latest(7L, GOAL, AnalysisMode.GENERAL);
        assertNotEquals(original.getTaskId(), replay.getTaskId());
        assertEquals(List.of("重新核验"), tasks.revisionFeedback(replay.getTaskId()).correctedTasks());
        assertEquals("REQUEUED", failure.getStatus());
    }

    @Test
    void sendFailureRemainsPendingAndCompensationReusesTaskIdentity() {
        AnalysisTask task = create();
        doThrow(new IllegalStateException("Broker unavailable")).when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        recovery().dispatch(task);
        assertEquals(AnalysisTask.PENDING, tasks.require(task.getTaskId()).getStatus());
        assertEquals(1, tasks.require(task.getTaskId()).getDispatchCount());
        reset(mq);
        List<AnalysisTaskMsg> sent = new ArrayList<>();
        doAnswer(i -> { sent.add(i.getArgument(1)); return null; })
                .when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        jdbc.update("UPDATE analysis_tasks SET next_dispatch_at=?", LocalDateTime.now().minusSeconds(1));
        recovery().dispatchPending();
        assertEquals(List.of(task.getTaskId()), sent.stream().map(AnalysisTaskMsg::getTaskId).toList());
        assertEquals(AnalysisTask.QUEUED, tasks.require(task.getTaskId()).getStatus());
        assertEquals(2, tasks.require(task.getTaskId()).getDispatchCount());
        consumer().onMessage(sent.getFirst());
        consumer().onMessage(sent.getFirst());
        assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
        verify(ai, times(1)).asyncAnalyze(7L, GOAL, AnalysisMode.GENERAL);
    }

    @Test
    void fastConsumerCannotBeOverwrittenByProducerConfirmation() {
        AnalysisTask task = create();
        doAnswer(i -> { tasks.claim(task); return null; })
                .when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        recovery().dispatch(task);
        assertEquals(AnalysisTask.RUNNING, tasks.require(task.getTaskId()).getStatus());
    }

    @Test
    void acceptedRequestCommitsBeforeSendingAndRemainsAcceptedWhenBrokerFails() {
        MediaFile file = new MediaFile(); file.setId(7L); file.setUserId(1L);
        doAnswer(i -> {
            AnalysisTaskMsg msg = i.getArgument(1);
            assertFalse(TransactionSynchronizationManager.isActualTransactionActive());
            assertNotNull(tasks.require(msg.getTaskId()));
            throw new IllegalStateException("Broker down");
        }).when(mq).syncSend(eq("analysis"), any(AnalysisTaskMsg.class), eq(800L));
        AnalysisDispatchService dispatch = new AnalysisDispatchService(media, redis, events, tasks, recovery(), 48);
        assertEquals(AnalysisDispatchService.SubmissionResult.ACCEPTED, dispatch.submit(file, GOAL, null));
        assertEquals(AnalysisTask.PENDING, tasks.latest(7L, GOAL, AnalysisMode.GENERAL).getStatus());
        assertEquals(AnalysisDispatchService.SubmissionResult.DUPLICATE, dispatch.submit(file, GOAL, null));
    }

    @Test
    void concurrentSubmissionsRespectTheCapAndDuplicatesCanStillAttach() throws Exception {
        var dispatch = new AnalysisDispatchService(media, redis, events, tasks, recovery(), 2);
        var send = new org.apache.rocketmq.client.producer.SendResult();
        send.setSendStatus(org.apache.rocketmq.client.producer.SendStatus.SEND_OK);
        var sendStarted = new CountDownLatch(2);
        var releaseSends = new CountDownLatch(1);
        when(mq.syncSend(eq("analysis"), any(AnalysisTaskMsg.class), eq(800L))).thenAnswer(call -> {
            sendStarted.countDown();
            assertTrue(releaseSends.await(10, TimeUnit.SECONDS));
            return send;
        });
        var callers = Executors.newFixedThreadPool(8);
        try {
            var submissions = new ArrayList<java.util.concurrent.Future<AnalysisDispatchService.SubmissionResult>>();
            for (long id = 1; id <= 8; id++) {
                MediaFile file = new MediaFile();
                file.setId(id);
                submissions.add(callers.submit(() -> dispatch.submit(file, GOAL, null)));
            }
            assertTrue(sendStarted.await(10, TimeUnit.SECONDS));
            assertEquals(2, tasks.countOutstanding());
            var mediaIds = jdbc.queryForList("SELECT media_id FROM analysis_tasks", Long.class);
            MediaFile duplicate = new MediaFile();
            duplicate.setId(mediaIds.getFirst());
            assertEquals(AnalysisDispatchService.SubmissionResult.DUPLICATE, dispatch.submit(duplicate, GOAL, null));
            releaseSends.countDown();
            var results = new ArrayList<AnalysisDispatchService.SubmissionResult>();
            for (var submitted : submissions) results.add(submitted.get(10, TimeUnit.SECONDS));
            assertEquals(2, Collections.frequency(results, AnalysisDispatchService.SubmissionResult.ACCEPTED));
            assertEquals(6, Collections.frequency(results, AnalysisDispatchService.SubmissionResult.AT_CAPACITY));
            verify(mq, times(2)).syncSend(eq("analysis"), any(AnalysisTaskMsg.class), eq(800L));

            var task = tasks.latest(mediaIds.getFirst(), GOAL, AnalysisMode.GENERAL);
            consumer().onMessage(task.toMessage());
            assertEquals(1, tasks.countOutstanding());
            MediaFile next = new MediaFile();
            next.setId(9L);
            assertEquals(AnalysisDispatchService.SubmissionResult.ACCEPTED, dispatch.submit(next, GOAL, null));
        } finally {
            releaseSends.countDown();
            callers.shutdownNow();
        }
    }

    @Test
    void pendingCompensationStopsAfterItsBudgetWithoutOverwritingAnExecutingTask() {
        AnalysisTask task = create();
        AnalysisTaskRecoveryService recovery = new AnalysisTaskRecoveryService(mapper, mq, "analysis", 1, 1, 600,
                events, tasks, modelQuota, reuse, 4, 800);
        doThrow(new IllegalStateException("Broker down")).when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        recovery.dispatch(task);
        jdbc.update("UPDATE analysis_tasks SET next_dispatch_at=?", LocalDateTime.now().minusSeconds(1));
        assertEquals(1, tasks.require(task.getTaskId()).getDispatchCount());
        assertEquals(1, mapper.due(LocalDateTime.now().plusSeconds(1)).size());
        recovery.dispatchPending();
        assertEquals(AnalysisTask.FAILED, tasks.require(task.getTaskId()).getStatus());
        AnalysisTask next = create();
        tasks.claim(next);
        assertEquals(0, mapper.expirePending(next.getTaskId(), next.getExecutionVersion(), 0));
    }

    @Test
    void overdueExecutionOnlyProducesWarningAndNeverGetsResubmitted() {
        AnalysisTask task = create();
        tasks.claim(task); tasks.startAttempt(task);
        jdbc.update("UPDATE analysis_tasks SET started_at=?", LocalDateTime.now().minusHours(1));
        recovery().warnOverdue();
        recovery().dispatchPending();
        assertEquals(AnalysisTask.RUNNING, tasks.require(task.getTaskId()).getStatus());
        verifyNoInteractions(mq);
    }
}
