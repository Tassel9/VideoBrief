package com.example.server.controller;

import com.example.server.config.ThreadPoolConfig;
import com.example.server.dto.VideoContext;
import com.example.server.service.*;
import com.example.server.service.mode.ModeRouter;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class AnalysisConcurrencyLoadTest {
    private static final int VIDEOS = 24, QUESTIONS = 32, INDEX_JOBS = 48;

    // Real controller, Spring wiring and bounded executors. External work is simulated with fixed service times.
    @Test
    @EnabledIfSystemProperty(named = "analysis.load", matches = "true")
    void compareMixedTraffic() throws Exception {
        for (int workers : List.of(2, 4, 8)) {
            for (int run = 0; run < 4; run++) {
                boolean isolate = run == 1 || run == 2;  // ABBA
                runBatch(workers, isolate);
            }
        }
    }

    private void runBatch(int workers, boolean isolate) throws Exception {
        try (var context = new AnnotationConfigApplicationContext();
             var consumers = Executors.newFixedThreadPool(workers)) {
            registerController(context);
            var controller = context.getBean(AnalysisController.class);
            var background = context.getBean("aiTaskExecutor", ThreadPoolTaskExecutor.class);
            var asr = context.getBean("asrExecutor", ThreadPoolTaskExecutor.class);
            var ocr = context.getBean("ocrExecutor", ThreadPoolTaskExecutor.class);
            var model = context.getBean("modelCallExecutor", ThreadPoolTaskExecutor.class);
            if (!isolate) ReflectionTestUtils.setField(controller, "interactiveExecutor", background);
            when(context.getBean(AgentCheckpointService.class).loadContext(1L))
                    .thenReturn(new VideoContext("mock-video", "goal", List.of()));

            long[] submitted = new long[QUESTIONS], wait = new long[QUESTIONS], response = new long[QUESTIONS];
            when(context.getBean(AiService.class).followUp(eq(1L), isNull(), anyString(), any())).thenAnswer(call -> {
                String question = call.getArgument(2);
                if (question.equals("warmup")) return "ok";
                int id = Integer.parseInt(question);
                wait[id] = System.nanoTime() - submitted[id];
                model.submit(() -> work(18)).get(10, TimeUnit.SECONDS);
                return "ok";
            });
            controller.followUp(1L, "warmup", null, null, 1L).get(5, TimeUnit.SECONDS);
            List<Future<?>> indexes = new ArrayList<>(), videos = new ArrayList<>(), replies = new ArrayList<>();
            long[] completion = new long[VIDEOS];
            long start = System.nanoTime();
            for (int i = 0; i < VIDEOS; i++) {
                int id = i;
                videos.add(consumers.submit(() -> {
                    var speech = asr.submit(() -> work(85));
                    var frames = ocr.submit(() -> work(55));
                    speech.get(10, TimeUnit.SECONDS);
                    frames.get(10, TimeUnit.SECONDS);
                    model.submit(() -> work(30)).get(10, TimeUnit.SECONDS);
                    completion[id] = System.nanoTime() - start;
                    return null;
                }));
            }
            for (int i = 0; i < INDEX_JOBS; i++) indexes.add(background.submit(() -> work(40)));
            for (int i = 0; i < QUESTIONS; i++) {
                int id = i;
                submitted[id] = System.nanoTime();
                replies.add(controller.followUp(1L, Integer.toString(id), null, null, 1L).thenAccept(result -> {
                    assertEquals("ok", result.data());
                    response[id] = System.nanoTime() - submitted[id];
                }));
                Thread.sleep(8);
            }
            for (var group : List.of(indexes, videos, replies)) {
                for (var future : group) future.get(10, TimeUnit.SECONDS);
            }
            double throughput = VIDEOS * 60e9 / Arrays.stream(completion).max().orElseThrow();
            System.out.printf(Locale.ROOT,
                    "mixed workers=%d isolated=%b video/min=%.1f videoP95ms=%.1f questionQueueP95ms=%.1f questionP95ms=%.1f%n",
                    workers, isolate, throughput, p95(completion), p95(wait), p95(response));
        }
    }

    private static void registerController(AnnotationConfigApplicationContext context) {
        for (Class<?> type : List.of(AiService.class, AnalysisDispatchService.class, AgentCheckpointService.class,
                AgentEvaluationService.class, AgentTelemetry.class, MediaService.class, TaskEventService.class,
                AnalysisStatusService.class, ModeRouter.class, AnalysisTaskService.class)) {
            context.getBeanFactory().registerSingleton(type.getSimpleName(), mock(type));
        }
        context.register(ThreadPoolConfig.class, AnalysisController.class);
        context.refresh();
    }

    @Test
    void followUpAndEvidenceUseTheBoundedInteractivePool() throws Exception {
        try (var context = new AnnotationConfigApplicationContext()) {
            org.springframework.test.context.support.TestPropertySourceUtils.addInlinedPropertiesToEnvironment(context,
                    "analysis.interactive.workers=1", "analysis.interactive.queue-capacity=1");
            registerController(context);
            var ctrl = context.getBean(AnalysisController.class);
            var ai = context.getBean(AiService.class);
            var entered = new CountDownLatch(1);
            var release = new CountDownLatch(1);
            when(context.getBean(AgentCheckpointService.class).loadContext(1L))
                    .thenReturn(new VideoContext("video", "goal", List.of()));
            when(ai.followUp(eq(1L), isNull(), eq("first"), any())).thenAnswer(call -> {
                assertEquals(ModelPriorityLimiter.Priority.INTERACTIVE, ModelPriorityLimiter.currentPriority());
                assertTrue(Thread.currentThread().getName().startsWith("Interactive-"));
                entered.countDown();
                assertTrue(release.await(5, TimeUnit.SECONDS));
                return "ok";
            });
            var first = ctrl.followUp(1L, "first", null, null, 1L);
            try {
                assertTrue(entered.await(5, TimeUnit.SECONDS));
                var second = ctrl.searchEvidence(1L, "queued", 1L);
                var busy = assertThrows(com.example.server.exception.BusinessException.class,
                        () -> ctrl.searchEvidence(1L, "full", 1L));
                assertEquals(503, busy.errorCode().httpStatus().value());
                release.countDown();
                assertEquals(0, second.get(5, TimeUnit.SECONDS).code());
            } finally {
                release.countDown();
            }
            assertEquals("ok", first.get(5, TimeUnit.SECONDS).data());
        }
    }

    private static void work(int ms) {
        try { Thread.sleep(ms); }
        catch (InterruptedException e) { Thread.currentThread().interrupt(); throw new IllegalStateException(e); }
    }

    private static double p95(long[] values) {
        Arrays.sort(values);
        return values[(int) Math.ceil(values.length * .95) - 1] / 1e6;
    }
}
