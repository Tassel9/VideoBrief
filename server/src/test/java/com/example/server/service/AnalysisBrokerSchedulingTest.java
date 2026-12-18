package com.example.server.service;

import com.example.server.controller.AnalysisController;
import com.example.server.controller.ApiExceptionHandler;
import com.example.server.dto.*;
import com.example.server.entity.*;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.*;
import org.apache.rocketmq.client.producer.*;
import org.apache.rocketmq.common.message.Message;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.apache.rocketmq.spring.support.RocketMQMessageConverter;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicLong;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@EnabledIfSystemProperty(named = "analysis.broker.bench", matches = "true")
class AnalysisBrokerSchedulingTest extends AnalysisTaskTestSupport {
    record Timing(long submitted, CompletableFuture<Long> finished, CompletableFuture<Long> started) {
        Timing() { this(System.nanoTime(), new CompletableFuture<>(), new CompletableFuture<>()); }
    }
    final Map<Long, Timing> timings = new ConcurrentHashMap<>();
    final Map<Long, AgentState> results = new ConcurrentHashMap<>();
    final AtomicLong ids = new AtomicLong();
    final Set<Long> executed = ConcurrentHashMap.newKeySet();

    @Test
    void compareWaitingForResultWithReturningAfterBrokerAcknowledgement() throws Exception {
        runComparison(4, null, null);
    }

    @Test
    @EnabledIfSystemProperty(named = "analysis.video.dir", matches = ".+")
    void compareConsumerCountsForVideoPreprocessing() throws Exception {
        Path clips = Path.of(System.getProperty("analysis.video.dir"));
        for (int workers : List.of(4, 8, 8, 4)) runComparison(workers, clips, null);
    }

    @Test
    @EnabledIfSystemProperty(named = "analysis.broker.pause-container", matches = ".+")
    void pausedBrokerTimesOutAndEveryAcceptedTaskRecovers() throws Exception {
        runComparison(4, null, System.getProperty("analysis.broker.pause-container"));
    }

    private void runComparison(int workers, Path clips, String pauseContainer) throws Exception {
        String address = System.getProperty("analysis.broker.address", "127.0.0.1:25176");
        String suffix = Long.toString(System.currentTimeMillis());
        String topic = "VideoBench" + suffix;
        var producer = new DefaultMQProducer("VideoProducer" + suffix);
        producer.setNamesrvAddr(address);
        producer.setVipChannelEnabled(false);
        producer.setRetryTimesWhenSendFailed(0);
        var listener = new DefaultMQPushConsumer("VideoConsumer" + suffix);
        listener.setNamesrvAddr(address);
        listener.setConsumeThreadMin(workers);
        listener.setConsumeThreadMax(workers);
        when(checkpoints.loadResult(anyLong(), anyString(), any(AnalysisMode.class)))
                .thenAnswer(i -> results.get((Long)i.getArgument(0)));
        doAnswer(i -> {
            long id = i.getArgument(0);
            assertTrue(executed.add(id), "Duplicate business execution for " + id);
            timings.get(id).started.complete(System.nanoTime());
            if (pauseContainer != null) Thread.sleep(100);
            else if (clips == null) Thread.sleep(id <= 4 ? 300 : 10_000);
            else extractMedia(clips.resolve("clip-" + ((id - 1) % 16) + ".mp4"));
            results.put(id, result("completed"));
            return null;
        }).when(ai).asyncAnalyze(anyLong(), anyString(), any(AnalysisMode.class));
        doAnswer(i -> {
            var message = new Message(topic, json.writeValueAsBytes(i.getArgument(1, AnalysisTaskMsg.class)));
            assertEquals(SendStatus.SEND_OK, producer.send(message).getSendStatus());
            return null;
        }).when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));
        when(mq.syncSend(eq("analysis"), any(AnalysisTaskMsg.class), anyLong())).thenAnswer(i ->
                producer.send(new Message(topic, json.writeValueAsBytes(i.getArgument(1, AnalysisTaskMsg.class))),
                        i.getArgument(2, Long.class)));
        var handler = consumer();
        listener.subscribe(topic, "*");
        listener.registerMessageListener((MessageListenerConcurrently)(messages, context) -> {
            for (var message : messages) {
                try {
                    var task = json.readValue(message.getBody(), AnalysisTaskMsg.class);
                    handler.onMessage(message);
                    assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
                    timings.get(task.getMediaId()).finished.complete(System.nanoTime());
                } catch (Exception | AssertionError e) {
                    e.printStackTrace();
                    return ConsumeConcurrentlyStatus.RECONSUME_LATER;
                }
            }
            return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
        });
        try {
            producer.start();
            producer.createTopic("TBW102", topic, 4, Map.of());
            listener.start();
            if (pauseContainer != null) {
                var template = new RocketMQTemplate();
                template.setProducer(producer);
                template.setMessageConverter(new RocketMQMessageConverter().getMessageConverter());
                var recovery = new AnalysisTaskRecoveryService(mapper, template, topic, 5, 2, 600,
                        events, tasks, modelQuota, reuse, 4, 800);
                var dispatch = new AnalysisDispatchService(media, redis, events, tasks, recovery, 24);
                runBatch(dispatch, 4, false); // Populate the producer's route cache before pausing the Broker.
                runFaultBatch(dispatch, recovery, pauseContainer, 24, true);
                runFaultBatch(dispatch, recovery, pauseContainer, 24, false);
                return;
            }
            var dispatch = new AnalysisDispatchService(media, redis, events, tasks, recovery(), 48);
            runBatch(dispatch, 4, false);
            if (clips == null) {
                runBatch(dispatch, 24, true);
                runBatch(dispatch, 24, false);
            } else {
                System.out.println("VIDEO_PREPROCESS workers=" + workers);
                runBatch(dispatch, 16, false);
            }
        } finally {
            listener.shutdown();
            producer.shutdown();
        }
    }

    private void runFaultBatch(AnalysisDispatchService dispatch, AnalysisTaskRecoveryService recovery,
                               String container, int count, boolean pause) throws Exception {
        var controller = new AnalysisController(ai, dispatch, checkpoints, null, null, media, events,
                null, null, Runnable::run, tasks);
        var mvc = MockMvcBuilders.standaloneSetup(controller).setControllerAdvice(new ApiExceptionHandler()).build();
        when(media.requireOwnedMedia(anyLong(), eq(1L))).thenAnswer(call -> {
            MediaFile file = new MediaFile();
            file.setId(call.getArgument(0));
            file.setUserId(1L);
            return file;
        });
        var taskIds = new ArrayList<String>();
        var mediaIds = new ArrayList<Long>();
        var ready = new CountDownLatch(count);
        var gate = new CountDownLatch(1);
        var durations = new ArrayList<Future<Long>>();
        if (pause) docker("pause", container);
        else docker("stop", "-t", "0", container);
        try (var callers = Executors.newFixedThreadPool(count)) {
            for (int i = 0; i < count; i++) {
                long id = ids.incrementAndGet();
                mediaIds.add(id);
                timings.put(id, new Timing());
                durations.add(callers.submit(() -> {
                    ready.countDown();
                    gate.await();
                    long start = System.nanoTime();
                    mvc.perform(post("/analysis/ai").param("id", Long.toString(id)).param("goal", GOAL)
                                    .requestAttr(AuthService.REQUEST_USER_ID, 1L))
                            .andExpect(status().isAccepted());
                    return System.nanoTime() - start;
                }));
            }
            try {
                assertTrue(ready.await(10, TimeUnit.SECONDS));
            } finally {
                gate.countDown();
            }
            for (var duration : durations) duration.get(10, TimeUnit.SECONDS);
            for (long mediaId : mediaIds) {
                var pending = tasks.latest(mediaId, GOAL, AnalysisMode.GENERAL);
                assertEquals(AnalysisTask.PENDING, pending.getStatus());
                assertEquals(1, pending.getDispatchCount());
                assertNotNull(pending.getLastError());
                taskIds.add(pending.getTaskId());
            }
            mvc.perform(post("/analysis/ai").param("id", "10000").param("goal", GOAL)
                            .requestAttr(AuthService.REQUEST_USER_ID, 1L))
                    .andExpect(status().isTooManyRequests());
            mvc.perform(post("/analysis/ai").param("id", mediaIds.getFirst().toString()).param("goal", GOAL)
                            .requestAttr(AuthService.REQUEST_USER_ID, 1L))
                    .andExpect(status().isConflict());
        } finally {
            docker(pause ? "unpause" : "start", container);
        }

        long recoveryStart = System.nanoTime();
        while (mediaIds.stream().anyMatch(id -> !timings.get(id).finished().isDone())
                && System.nanoTime() - recoveryStart < TimeUnit.SECONDS.toNanos(20)) {
            recovery.dispatchPending();
            Thread.sleep(100);
        }
        for (String taskId : taskIds) assertEquals(AnalysisTask.SUCCESS, tasks.require(taskId).getStatus());
        for (long id : mediaIds) verify(ai, times(1)).asyncAnalyze(id, GOAL, AnalysisMode.GENERAL);
        var samples = new ArrayList<Long>();
        for (var duration : durations) samples.add(duration.get());
        samples.sort(Long::compareTo);
        double p95 = samples.get((int) Math.ceil(count * .95) - 1) / 1e6;
        long compensationSends = taskIds.stream().filter(id -> tasks.require(id).getDispatchCount() > 1).count();
        System.out.printf(Locale.ROOT,
                "BROKER_FAULT fault=%s accepted=%d completed=%d httpP95ms=%.1f httpMaxMs=%.1f tasksWithResend=%d%n",
                pause ? "paused" : "stopped", count, taskIds.size(), p95, samples.getLast() / 1e6, compensationSends);
        assertTrue(p95 < 3000, "HTTP acceptance P95 with the Broker paused: " + p95);
        if (!pause) assertEquals(count, compensationSends, "Stopped Broker must require a resend of every task");
    }

    private static void docker(String... arguments) throws Exception {
        var command = new ArrayList<>(List.of("docker"));
        command.addAll(List.of(arguments));
        var child = new ProcessBuilder(command).inheritIO().start();
        if (!child.waitFor(12, TimeUnit.SECONDS)) {
            child.destroyForcibly();
            fail("Docker command did not finish: " + command);
        }
        assertEquals(0, child.exitValue());
    }

    private static void extractMedia(Path clip) throws Exception {
        Path output = Files.createTempDirectory("broker-ffmpeg-");
        try {
            Process ffmpeg = new ProcessBuilder(System.getProperty("analysis.ffmpeg", "ffmpeg"),
                    "-v", "error", "-i", clip.toString(), "-vn", "-ac", "1", "-ar", "16000",
                    output.resolve("audio.wav").toString(), "-an", "-vf",
                    "select=eq(n\\,0)+gt(scene\\,0.35)+gte(t-prev_selected_t\\,30)",
                    "-fps_mode", "vfr", output.resolve("frame_%06d.jpg").toString())
                    .redirectError(ProcessBuilder.Redirect.INHERIT).start();
            try {
                assertTrue(ffmpeg.waitFor(60, TimeUnit.SECONDS));
                assertEquals(0, ffmpeg.exitValue());
                assertTrue(Files.size(output.resolve("audio.wav")) > 44);
                assertTrue(Files.size(output.resolve("frame_000001.jpg")) > 0);
            } finally {
                if (ffmpeg.isAlive()) ffmpeg.destroyForcibly().waitFor();
            }
        } finally {
            try (var files = Files.list(output)) {
                for (Path file : files.toList()) Files.delete(file);
            }
            Files.delete(output);
        }
    }

    void runBatch(AnalysisDispatchService dispatch, int count, boolean waitForResult) throws Exception {
        var gate = new CountDownLatch(1);
        var ready = new CountDownLatch(count);
        var samples = new Timing[count];
        var latencies = new long[count];
        try (var callers = Executors.newFixedThreadPool(count)) {
            var submitted = new ArrayList<Future<?>>();
            for (int i = 0; i < count; i++) {
                int slot = i;
                submitted.add(callers.submit(() -> {
                    long id = ids.incrementAndGet();
                    var file = new MediaFile();
                    file.setId(id);
                    ready.countDown();
                    gate.await();
                    var timing = new Timing();
                    samples[slot] = timing;
                    timings.put(id, timing);
                    assertEquals(AnalysisDispatchService.SubmissionResult.ACCEPTED, dispatch.submit(file, GOAL, null));
                    if (waitForResult) timing.finished.get(120, TimeUnit.SECONDS);
                    latencies[slot] = System.nanoTime() - timing.submitted;
                    return null;
                }));
            }
            assertTrue(ready.await(5, TimeUnit.SECONDS));
            long start = System.nanoTime();
            gate.countDown();
            for (var call : submitted) call.get(125, TimeUnit.SECONDS);
            for (var timing : samples) timing.finished.get(120, TimeUnit.SECONDS);
            int index = (int)Math.ceil(count * .95) - 1;
            var delays = Arrays.stream(samples).mapToLong(s -> s.started.join() - s.submitted).sorted().toArray();
            long last = Arrays.stream(samples).mapToLong(s -> s.finished.join()).max().orElseThrow();
            Arrays.sort(latencies);
            System.out.printf(Locale.ROOT, "BROKER_BENCH n=%d wait=%s returnP95ms=%.1f untilWorkP95ms=%.1f batchMs=%.1f%n",
                    count, waitForResult, latencies[index]/1e6, delays[index]/1e6, (last-start)/1e6);
        }
    }
}


