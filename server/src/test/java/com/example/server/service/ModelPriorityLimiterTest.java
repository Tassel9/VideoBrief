package com.example.server.service;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.PriorityQueue;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

import org.junit.jupiter.api.Test;
import static com.example.server.service.ModelPriorityLimiter.Priority.*;
import static org.junit.jupiter.api.Assertions.*;

class ModelPriorityLimiterTest {
    @Test
    void quotaPreviewWaitsForBothDimensionsAndDoesNotChargeTheBatch() {
        var clock = new AtomicLong();
        var limiter = new ModelPriorityLimiter(60, 1000, .8, .75, 50, clock::get);
        limiter.acquire(BACKGROUND, 400);
        clock.set(TimeUnit.SECONDS.toNanos(30));
        limiter.acquire(INTERACTIVE, 400);
        assertEquals(new ModelPriorityLimiter.BackgroundWindow(0, 60_000),
                limiter.backgroundWindow(List.of(450L, 450L)));
        clock.set(TimeUnit.SECONDS.toNanos(90));
        assertEquals(new ModelPriorityLimiter.BackgroundWindow(1, 0),
                limiter.backgroundWindow(List.of(450L, 450L)));
        limiter.acquire(BACKGROUND, 450);
    }

    @Test
    void measureTwentyMinutesOfQuotaContentionAndBacklogRecovery() {
        var shared = runPeakTraffic(1);
        var priority = runPeakTraffic(.8);
        assertEquals(60, shared.peakRollingRpm());
        assertTrue(shared.minutesAtRpmLimit() > 1);
        assertTrue(shared.online429() > priority.online429());
        assertTrue(priority.peakQueuedVideos() > 12);
        for (var result : List.of(shared, priority)) {
            assertEquals(176, result.onlineAnswers() + result.online429());
            assertEquals(240, result.completedVideos());
            assertEquals(960, result.totalBackgroundCalls());
            assertTrue(result.backgroundCallsDuringTraffic() > 0);
        }
    }

    private static PeakTrafficResult runPeakTraffic(double threshold) {
        return runPeakTraffic(threshold, RetryPolicy.FIXED_DELAY);
    }

    @Test
    void compareQuotaRetryTimingDuringTheSamePeakTraffic() {
        var fixed = runPeakTraffic(.8, RetryPolicy.FIXED_DELAY);
        var releaseAware = runPeakTraffic(.8, RetryPolicy.WINDOW_RELEASE_PER_TASK);
        var fifoWithQuotaDispatch = runPeakTraffic(1, RetryPolicy.QUOTA_BATCH);
        var queueWakeup = runPeakTraffic(.8, RetryPolicy.QUOTA_BATCH);
        assertEquals(240, releaseAware.completedVideos());
        assertEquals(960, releaseAware.totalBackgroundCalls());
        assertEquals(176, releaseAware.onlineAnswers() + releaseAware.online429());
        assertTrue(releaseAware.drainAfterTrafficMs() < fixed.drainAfterTrafficMs());
        assertEquals(240, queueWakeup.completedVideos());
        assertEquals(960, queueWakeup.totalBackgroundCalls());
        assertEquals(176, queueWakeup.onlineAnswers() + queueWakeup.online429());
        assertTrue(queueWakeup.onlineAnswers() > fifoWithQuotaDispatch.onlineAnswers());
        assertTrue(queueWakeup.drainAfterTrafficMs() < fixed.drainAfterTrafficMs());
        assertTrue(queueWakeup.backgroundDeferrals() < fixed.backgroundDeferrals());
    }

    private enum RetryPolicy { FIXED_DELAY, WINDOW_RELEASE_PER_TASK, QUOTA_BATCH }
    private enum OnlineWait { IMMEDIATE, FIFO_2S, CONTINUATION_FIRST_2S }
    private enum VideoPacing { DEFER, WAIT, WAIT_AND_PROTECT_STARTS, YIELD_START_ONCE }

    @Test
    void compareLocalPacingAndVideoStartProtection() throws IOException {
        var csv = new StringBuilder("scale,burstOffsetMs,policy,answers,online429,onlineP99Ms,videos,bgCalls20m,onlineCalls20m,midVideoDeferrals,totalDeferrals,localWaits,maxStepWaitMs,drainMs,maxFirstWaitMs,videoP99Ms,peakRpm\n");
        for (int scale : List.of(2, 3, 4)) {
            for (long offset : scale == 2 ? List.of(25_000L, 42_000L) : List.of(25_000L)) {
                for (String policy : List.of("DEFAULT", "DEFER", "WAIT", "WAIT_AND_PROTECT_STARTS", "YIELD_START_ONCE")) {
                    var w = new Workload(.8, 750, RetryPolicy.QUOTA_BATCH, !policy.equals("DEFAULT"));
                    if (!policy.equals("DEFAULT")) w.videoPacing = VideoPacing.valueOf(policy);
                    var result = runPeakTraffic(w, .8, RetryPolicy.QUOTA_BATCH, scale, offset);
                    assertEquals(120 * scale, result.completedVideos());
                    assertEquals(480 * scale, result.totalBackgroundCalls());
                    assertEquals(88 * scale, result.onlineAnswers() + result.online429());
                    assertTrue(result.peakRollingRpm() <= 60);
                    if (scale == 2 && offset == 25_000 && w.videoPacing == VideoPacing.YIELD_START_ONCE) {
                        assertEquals(0, result.online429());
                        assertTrue(w.deferralsMidVideo < 383);
                        assertTrue(result.drainAfterTrafficMs() < 530_000);
                        assertTrue(result.maxWaitToFirstModelCallMs() < 642_000);
                    }
                    var videoTimes = w.videoTurnaround.stream().sorted().toList();
                    var answerTimes = w.completedAnswerTimes.stream().sorted().toList();
                    csv.append(String.format(Locale.ROOT, "%.1f,%d,%s,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d%n",
                            scale / 2.0, offset, policy, result.onlineAnswers(), result.online429(),
                            answerTimes.get((int) Math.ceil(.99 * answerTimes.size()) - 1), result.completedVideos(),
                            result.backgroundCallsDuringTraffic(), result.onlineCallsDuringTraffic(), w.deferralsMidVideo,
                            result.backgroundDeferrals(), w.localWaits, w.maxLocalWaitMs, result.drainAfterTrafficMs(),
                            result.maxWaitToFirstModelCallMs(), videoTimes.get((int) Math.ceil(.99 * videoTimes.size()) - 1),
                            result.peakRollingRpm()));
                }
            }
        }
        Files.writeString(Path.of("target/quota-video-pacing.csv"), csv);
    }

    @Test
    void compareBoundedWaitAtTheLateBurst() {
        for (OnlineWait policy : OnlineWait.values()) {
            var workload = new Workload(.8, 750, RetryPolicy.QUOTA_BATCH, true);
            workload.onlineWait = policy;
            var result = runPeakTraffic(workload, .8, RetryPolicy.QUOTA_BATCH, 2, 42_000L);
            var times = workload.completedAnswerTimes.stream().sorted().toList();
            System.out.printf("lateBurstWait=%s answers=%d online429=%d p99Ms=%d maxMs=%d drainMs=%d%n",
                    policy, result.onlineAnswers(), result.online429(),
                    times.get((int) Math.ceil(times.size() * .99) - 1), times.getLast(), result.drainAfterTrafficMs());
            assertEquals(240, result.completedVideos());
            assertEquals(176, result.onlineAnswers() + result.online429());
        }
    }

    @Test
    void compareWaitAndContinuationPriorityAtASingleSlotRelease() {
        for (OnlineWait policy : OnlineWait.values()) {
            var w = new Workload(.8, 750, RetryPolicy.QUOTA_BATCH, true);
            w.onlineWait = policy;
            // One background slot expires at 60 s. The next one expires at 70 s.
            w.schedule(0, () -> w.limiter.settle(w.limiter.acquire(BACKGROUND, 2798), 1150));
            for (int second = 10; second <= 22; second++) {
                w.schedule(second * 1000L, () -> w.limiter.settle(w.limiter.acquire(BACKGROUND, 2798), 1150));
            }
            w.schedule(50_000, () -> {
                for (int i = 0; i < 44; i++) w.limiter.settle(w.limiter.acquire(INTERACTIVE, 2948), 1150);
            });
            w.submitQuestion(55_000, 3);  // Last step becomes ready at 58.6 s.
            w.submitQuestion(58_500, 3);  // First step arrives 100 ms earlier.
            var result = w.run();
            int completed = policy == OnlineWait.CONTINUATION_FIRST_2S ? 1 : 0;
            assertEquals(completed, result.firstAttemptAnswers());
            assertEquals(2 - completed, result.questionsAskedToRetry());
            assertEquals(policy == OnlineWait.IMMEDIATE ? 2 : 3, w.totalOnlineCalls);
            if (completed == 1) assertEquals(List.of(6800L), w.completedAnswerTimes);
        }
    }

    @Test
    void replayPacedBorrowingAgainstBothControls() throws IOException {
        var report = new StringBuilder("scale,policy,answers,online429,bgCalls20m,onlineCalls20m,idle20m,drainMs,deferrals,videos,p99CompletedAnswerMs,maxFirstVideoWaitMs,peakRpm,peakTpm20m,deferralsMidVideo,deferralsPacing\n");
        for (int scale : List.of(2, 3, 4)) {
            for (String policy : List.of("fifo", "priority", "paced")) {
                double threshold = policy.equals("fifo") ? 1 : .8;
                boolean paced = policy.equals("paced");
                var workload = new Workload(threshold, 750, RetryPolicy.QUOTA_BATCH, paced);
                if (scale == 2 && paced)
                    workload.trace = new StringBuilder("time_ms,event,online_stage,model_rpm,background_rpm,queued_videos,free_workers,reason\n");
                var result = runPeakTraffic(workload, threshold, RetryPolicy.QUOTA_BATCH, scale);
                int bg = result.backgroundCallsDuringTraffic();
                int online = result.onlineCallsDuringTraffic();
                var times = workload.completedAnswerTimes.stream().sorted().toList();
                long p99 = times.get((int) Math.ceil(times.size() * .99) - 1);
                report.append(String.format(Locale.ROOT, "%.1f,%s,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d%n",
                        scale / 2.0, policy, result.onlineAnswers(), result.online429(), bg, online,
                        1200 - bg - online, result.drainAfterTrafficMs(), result.backgroundDeferrals(),
                        result.completedVideos(), p99, result.maxWaitToFirstModelCallMs(), result.peakRollingRpm(),
                        workload.peakTpm, workload.deferralsMidVideo, workload.deferralsPacing));
                if (workload.trace != null) Files.writeString(Path.of("target/quota-paced.csv"), workload.trace);
                assertEquals(120 * scale, result.completedVideos());
                assertEquals(480 * scale, result.totalBackgroundCalls());
                assertEquals(88 * scale, result.onlineAnswers() + result.online429());
                assertTrue(result.peakRollingRpm() <= 60);
                if (scale == 2 && paced) {
                    assertEquals(176, result.onlineAnswers());
                    assertTrue(bg + online > 997);
                    assertTrue(result.drainAfterTrafficMs() < 614_000);
                }
            }
        }
        Files.writeString(Path.of("target/quota-paced-comparison.csv"), report);
    }

    private static PeakTrafficResult runPeakTraffic(double threshold, RetryPolicy retryPolicy) {
        var workload = new Workload(threshold, 750, retryPolicy);
        return runPeakTraffic(workload, threshold, retryPolicy, 2);
    }

    @Test
    void captureQuotaTimeline() throws IOException {
        var workload = new Workload(.8, 750, RetryPolicy.QUOTA_BATCH);
        workload.trace = new StringBuilder("time_ms,event,online_stage,model_rpm,background_rpm,queued_videos,free_workers,reason\n");
        runPeakTraffic(workload, .8, RetryPolicy.QUOTA_BATCH, 2);
        Files.writeString(Path.of("target", "quota-baseline.csv"), workload.trace);
    }

    @Test
    void evaluateSingleFactorQuotaChanges() {
        runPeakTraffic(.75, RetryPolicy.QUOTA_BATCH);
        runPeakTraffic(.70, RetryPolicy.QUOTA_BATCH);
    }

    @Test
    void compareFifoAndPriorityAsTrafficIncreases() {
        for (int twiceScale : List.of(3, 4)) {
            for (double threshold : List.of(1.0, .8)) {
                var workload = new Workload(threshold, 750, RetryPolicy.QUOTA_BATCH);
                var result = runPeakTraffic(workload, threshold, RetryPolicy.QUOTA_BATCH, twiceScale);
                assertEquals(120 * twiceScale, result.completedVideos());
                assertEquals(88 * twiceScale, result.onlineAnswers() + result.online429());
                assertTrue(result.peakRollingRpm() <= 60);
            }
        }
    }

    private static PeakTrafficResult runPeakTraffic(Workload workload, double threshold, RetryPolicy retryPolicy,
                                                   int twiceScale) {
        return runPeakTraffic(workload, threshold, retryPolicy, twiceScale, 25_000L);
    }

    @Test
    void checkPacingWithBurstsAtDifferentTimes() {
        for (long burstMs : List.of(12_000L, 42_000L)) {
            for (boolean paced : List.of(false, true)) {
                var workload = new Workload(.8, 750, RetryPolicy.QUOTA_BATCH, paced);
                var result = runPeakTraffic(workload, .8, RetryPolicy.QUOTA_BATCH, 2, burstMs);
                System.out.printf("burstOffsetMs=%d paced=%s answers=%d online429=%d drainMs=%d%n",
                        burstMs, paced, result.onlineAnswers(), result.online429(), result.drainAfterTrafficMs());
                assertEquals(240, result.completedVideos());
                assertEquals(176, result.onlineAnswers() + result.online429());
            }
        }
    }

    private static PeakTrafficResult runPeakTraffic(Workload workload, double threshold, RetryPolicy retryPolicy,
                                                   int twiceScale, long burstOffsetMs) {
        int videosPerMinute = 6 * twiceScale;
        int questionsPerMinute = 4 * twiceScale;
        for (int minute = 0; minute < 20; minute++) {
            long minuteStart = minute * 60_000L;
            workload.submitVideos(videosPerMinute, minuteStart);
            // The uncached single-round follow-up has a Planner, Executor and Critic call.
            for (int question = 0; question < questionsPerMinute; question++) {
                workload.submitQuestion(minuteStart + question * 60_000L / questionsPerMinute, 3);
            }
            if (minute % 5 == 4) {
                int burstQuestions = 2 * twiceScale;
                for (int question = 0; question < burstQuestions; question++) {
                    workload.submitQuestion(minuteStart + burstOffsetMs + question * 6000L / burstQuestions, 3);
                }
            }
        }
        workload.captureTrafficEnd(20 * 60_000L);
        var finished = workload.run();
        var result = new PeakTrafficResult(finished.firstAttemptAnswers(), finished.questionsAskedToRetry(),
                finished.completedVideos(), workload.totalBackgroundCalls, workload.backgroundCallsAtTrafficEnd,
                workload.totalOnlineCalls, workload.onlineCallsAtTrafficEnd,
                workload.peakRollingRpm, workload.backgroundAtPeakRpm,
                workload.saturatedMinutes.size(), workload.peakQueuedVideos, workload.unfinishedAtTrafficEnd,
                workload.backgroundDeferrals, workload.maxWaitToFirstModelCallMs, workload.maxVideoTurnaroundMs,
                Math.max(0, finished.lastVideoCompletedAtMs() - 20 * 60_000L));
        System.out.printf(Locale.ROOT, "peak-traffic scale=%.1f threshold=%.2f retryPolicy=%s %s%n",
                twiceScale / 2.0, threshold, retryPolicy, result);
        return result;
    }

    private record PeakTrafficResult(int onlineAnswers, int online429, int completedVideos,
                                     int totalBackgroundCalls, int backgroundCallsDuringTraffic,
                                     int totalOnlineCalls, int onlineCallsDuringTraffic, int peakRollingRpm,
                                     int backgroundAtPeakRpm,
                                     int minutesAtRpmLimit, int peakQueuedVideos, int unfinishedAtTrafficEnd,
                                     int backgroundDeferrals, long maxWaitToFirstModelCallMs,
                                     long maxVideoTurnaroundMs, long drainAfterTrafficMs) {}

    @Test
    void compareSustainedAnswerCapacityUnderBacklog() {
        int sharedCapacity = sustainedAnswerCapacity(1);
        int priorityCapacity = sustainedAnswerCapacity(.8);
        assertTrue(priorityCapacity > sharedCapacity);
        var sharedAtTarget = runSustainedWorkload(1, priorityCapacity);
        var priorityAtTarget = runSustainedWorkload(.8, priorityCapacity);
        assertTrue(sharedAtTarget.worstRejections() > 0);
        assertEquals(0, priorityAtTarget.worstRejections());
        System.out.printf(Locale.ROOT, "sustained comparison offeredPerMinute=%d shared=%s priority=%s%n",
                priorityCapacity, sharedAtTarget, priorityAtTarget);
    }

    private static int sustainedAnswerCapacity(double threshold) {
        int capacity = 0;
        for (int perMinute = 1; perMinute <= 60; perMinute++) {
            var result = runSustainedWorkload(threshold, perMinute);
            System.out.printf(Locale.ROOT, "sustained threshold=%.2f offeredPerMinute=%d %s%n",
                    threshold, perMinute, result);
            if (result.worstRejections() > 0) break;
            capacity = perMinute;
        }
        return capacity;
    }

    private static SustainedResult runSustainedWorkload(double threshold, int perMinute) {
        int worstRejections = 0;
        long slowestBacklogDrainMs = 0;
        // Start after background workers have had time to consume most of a window.
        // Run four full minutes with three different relative arrival phases.
        for (long startMs : List.of(24_000L, 26_000L, 28_000L)) {
            var workload = new Workload(threshold, 750);
            for (long videoArrival : List.of(0L, 60_000L, 120_000L)) {
                workload.submitVideos(24, videoArrival);
            }
            for (int question = 0; question < 4 * perMinute; question++) {
                workload.submitQuestion(startMs + question * 60_000L / perMinute);
            }
            var result = workload.run();
            assertEquals(72, result.completedVideos());
            assertEquals(4 * perMinute, result.firstAttemptAnswers() + result.questionsAskedToRetry());
            worstRejections = Math.max(worstRejections, result.questionsAskedToRetry());
            slowestBacklogDrainMs = Math.max(slowestBacklogDrainMs, result.lastVideoCompletedAtMs());
        }
        return new SustainedResult(worstRejections, slowestBacklogDrainMs);
    }

    private record SustainedResult(int worstRejections, long slowestBacklogDrainMs) {}

    @Test
    void compareAnswerCompletionDuringVideoAnalysisBacklog() {
        var quiet = compareWorkload("quiet", 6, 8, 750);
        assertEquals(quiet.shared(), quiet.priority());

        var requestPeak = compareWorkload("request-peak", 24, 24, 750);
        assertTrue(requestPeak.priority().firstAttemptAnswers() >
                requestPeak.shared().firstAttemptAnswers());

        var tokenPeak = compareWorkload("token-peak", 24, 24, 3500);
        assertTrue(tokenPeak.priority().firstAttemptAnswers() >
                tokenPeak.shared().firstAttemptAnswers());
    }

    private static Comparison compareWorkload(String name, int videos, int questions, int videoInputTokens) {
        var shared = new Workload(1, videos, questions, videoInputTokens).run();
        var priority = new Workload(.8, videos, questions, videoInputTokens).run();
        for (var result : new WorkloadResult[] {shared, priority}) {
            assertEquals(videos, result.completedVideos());
            assertEquals(questions, result.firstAttemptAnswers() + result.questionsAskedToRetry());
        }
        System.out.printf(Locale.ROOT, "%s videos=%d questions=%d shared=%s priority=%s%n",
                name, videos, questions, shared, priority);
        return new Comparison(shared, priority);
    }

    private record Comparison(WorkloadResult shared, WorkloadResult priority) {}

    private record WorkloadResult(int firstAttemptAnswers, int questionsAskedToRetry,
                                  int completedVideos, long lastVideoCompletedAtMs) {}

    // Virtual time isolates quota effects. Four analysis workers process independent,
    // checkpointed stages. The mock provider completes all accepted calls.
    private static final class Workload {
        private static final int OUTPUT_RESERVATION = 2048;
        private static final int VIDEO_STAGES = 4;
        private static final long VIDEO_STAGE_MS = 2000;
        private static final long ANSWER_MS = 1800;
        private static final long RETRY_DELAY_MS = 60_000;
        private static final long QUOTA_SCAN_MS = 2000;
        private static final int QUOTA_BATCH_SIZE = 4;
        private final ArrayDeque<VideoProgress> readyVideos = new ArrayDeque<>();
        private final PriorityQueue<VideoProgress> quotaWaiting = new PriorityQueue<>(
                Comparator.comparingInt(VideoProgress::id));
        private final ArrayDeque<Admission> rollingAdmissions = new ArrayDeque<>();
        private final Set<Long> saturatedMinutes = new HashSet<>();
        private final PriorityQueue<Event> events = new PriorityQueue<>(
                Comparator.comparingLong(Event::atMs).thenComparingLong(Event::sequence));
        private final ModelPriorityLimiter limiter;
        private final int videoInputTokens;
        private final RetryPolicy retryPolicy;
        private long nowMs;
        private long sequence;
        private int freeWorkers = 4;
        private int answered;
        private int retryPrompts;
        private int completedVideos;
        private long lastVideoCompletedAtMs;
        private int totalBackgroundCalls;
        private int totalOnlineCalls;
        private int backgroundCallsAtTrafficEnd;
        private int onlineCallsAtTrafficEnd;
        private int backgroundsInWindow;
        private long rollingTokens;
        private long peakTpm;
        private int deferralsMidVideo;
        private int deferralsPacing;
        private VideoPacing videoPacing = VideoPacing.DEFER;
        private int localWaits;
        private long maxLocalWaitMs;
        private final List<Long> videoTurnaround = new java.util.ArrayList<>();
        private int peakRollingRpm;
        private int backgroundAtPeakRpm;
        private int queuedVideos;
        private int peakQueuedVideos;
        private int unfinishedAtTrafficEnd;
        private int backgroundDeferrals;
        private long maxWaitToFirstModelCallMs;
        private long maxVideoTurnaroundMs;
        private long trafficEndMs = Long.MAX_VALUE;
        private boolean quotaScanScheduled;
        private int nextVideoId;
        private StringBuilder trace;
        private final List<Long> completedAnswerTimes = new java.util.ArrayList<>();
        private OnlineWait onlineWait = OnlineWait.IMMEDIATE;
        private final List<OnlineStep> waitingOnline = new java.util.ArrayList<>();
        private static final long ONLINE_WAIT_MS = 2000;
        private record OnlineStep(int stagesRemaining, long submittedAtMs, long readyAtMs) {
            boolean continuation() { return readyAtMs > submittedAtMs; }
        }

        Workload(double threshold, int videos, int questions, int videoInputTokens) {
            this(threshold, videoInputTokens);
            submitVideos(videos, 0);
            for (int question = 0; question < questions; question++) {
                long submittedAtMs = questions <= 8 ? 8000L + question * 2000L
                        : 22_000L + question / 12 * 62_000L + question % 12 * 2000L;
                submitQuestion(submittedAtMs);
            }
        }

        Workload(double threshold, int videoInputTokens) {
            this(threshold, videoInputTokens, RetryPolicy.FIXED_DELAY);
        }

        Workload(double threshold, int videoInputTokens, RetryPolicy retryPolicy) {
            this(threshold, videoInputTokens, retryPolicy, false);
        }

        Workload(double threshold, int videoInputTokens, RetryPolicy retryPolicy, boolean paced) {
            limiter = new ModelPriorityLimiter(60, 120_000, threshold, .75, OUTPUT_RESERVATION,
                    () -> TimeUnit.MILLISECONDS.toNanos(nowMs), paced);
            this.videoInputTokens = videoInputTokens;
            this.retryPolicy = retryPolicy;
        }

        void submitVideos(int count, long atMs) {
            schedule(atMs, () -> {
                queuedVideos += count;
                for (int video = 0; video < count; video++) {
                    readyVideos.addLast(new VideoProgress(nextVideoId++, atMs, VIDEO_STAGES));
                }
            });
        }

        void submitQuestion(long atMs) {
            submitQuestion(atMs, 1);
        }

        void submitQuestion(long atMs, int stages) {
            schedule(atMs, () -> answer(stages, atMs));
        }

        void captureTrafficEnd(long atMs) {
            trafficEndMs = atMs;
            if (trace != null) {
                for (long sampleAtMs = 0; sampleAtMs < atMs; sampleAtMs += 1000) {
                    schedule(sampleAtMs, this::recordQuotaSample);
                }
            }
            schedule(atMs, () -> {
                backgroundCallsAtTrafficEnd = totalBackgroundCalls;
                onlineCallsAtTrafficEnd = totalOnlineCalls;
                unfinishedAtTrafficEnd = queuedVideos + 4 - freeWorkers;
            });
        }

        WorkloadResult run() {
            dispatchVideos();
            while (!events.isEmpty()) {
                Event event = events.remove();
                nowMs = event.atMs();
                assertTrue(nowMs < 3_600_000, "The simulated backlog must drain within the test horizon");
                event.action().run();
                dispatchVideos();
                peakQueuedVideos = Math.max(peakQueuedVideos, queuedVideos);
            }
            return new WorkloadResult(answered, retryPrompts, completedVideos, lastVideoCompletedAtMs);
        }

        private void dispatchVideos() {
            while (freeWorkers > 0 && !readyVideos.isEmpty()) {
                freeWorkers--;
                queuedVideos--;
                runVideoStage(readyVideos.removeFirst());
            }
        }

        private void runVideoStage(VideoProgress video) {
            runVideoStage(video, nowMs);
        }

        private void runVideoStage(VideoProgress video, long firstTryMs) {
            try {
                boolean guardedStart = (videoPacing == VideoPacing.WAIT_AND_PROTECT_STARTS
                        || (videoPacing == VideoPacing.YIELD_START_ONCE && nowMs == firstTryMs))
                        && video.remainingStages() == VIDEO_STAGES;
                var charge = limiter.acquire(BACKGROUND, videoInputTokens + OUTPUT_RESERVATION, guardedStart);
                Admission admission = recordAdmission(true);
                if (video.remainingStages() == VIDEO_STAGES) {
                    maxWaitToFirstModelCallMs = Math.max(maxWaitToFirstModelCallMs, nowMs - video.submittedAtMs());
                }
                schedule(nowMs + VIDEO_STAGE_MS, () -> {
                    limiter.settle(charge, videoInputTokens + 400);
                    recordSettlement(admission, videoInputTokens + 400);
                    if (video.remainingStages() > 1) {
                        runVideoStage(new VideoProgress(video.id(), video.submittedAtMs(), video.remainingStages() - 1));
                    } else {
                        completedVideos++;
                        lastVideoCompletedAtMs = nowMs;
                        videoTurnaround.add(nowMs - video.submittedAtMs());
                        maxVideoTurnaroundMs = Math.max(maxVideoTurnaroundMs, nowMs - video.submittedAtMs());
                        freeWorkers++;
                    }
                });
            } catch (ModelPriorityLimiter.Limited limited) {
                if (videoPacing != VideoPacing.DEFER && limited.pacingWaitMs() > 0) {
                    // The same consumer keeps its slot until it retries. Other events, including online arrivals, run.
                    long wakeMs = nowMs + limited.pacingWaitMs();
                    maxLocalWaitMs = Math.max(maxLocalWaitMs, wakeMs - firstTryMs);
                    localWaits++;
                    schedule(wakeMs, () -> runVideoStage(video, firstTryMs));
                    return;
                }
                freeWorkers++;
                queuedVideos++;
                backgroundDeferrals++;
                if (video.remainingStages() < VIDEO_STAGES) deferralsMidVideo++;
                if (limited.block() == ModelPriorityLimiter.QuotaBlock.BACKGROUND_PACING) deferralsPacing++;
                deferVideo(video);
            }
        }

        private void answer(int stagesRemaining, long submittedAtMs) {
            var step = new OnlineStep(stagesRemaining, submittedAtMs, nowMs);
            if (waitingOnline.isEmpty()) {
                if (admitStep(step)) return;
                if (onlineWait == OnlineWait.IMMEDIATE) {
                    retryPrompts++;
                    return;
                }
                schedule(nowMs + 100, this::retryWaitingOnline);
            }
            waitingOnline.add(step);
        }

        // Virtual, nonblocking dispatcher with a 100 ms wake-up while a call is waiting.
        private void retryWaitingOnline() {
            if (onlineWait == OnlineWait.CONTINUATION_FIRST_2S) {
                waitingOnline.sort(Comparator.comparing(OnlineStep::continuation).reversed()
                        .thenComparingLong(OnlineStep::readyAtMs));
            }
            var it = waitingOnline.iterator();
            while (it.hasNext()) {
                OnlineStep step = it.next();
                long age = nowMs - step.readyAtMs();
                if (age <= ONLINE_WAIT_MS && admitStep(step)) {
                    it.remove();
                } else if (age >= ONLINE_WAIT_MS) {
                    it.remove();
                    retryPrompts++;
                }
            }
            if (!waitingOnline.isEmpty()) {
                long deadline = waitingOnline.stream().mapToLong(s -> s.readyAtMs() + ONLINE_WAIT_MS).min().orElseThrow();
                schedule(Math.min(nowMs + 100, deadline), this::retryWaitingOnline);
            }
        }

        private boolean admitStep(OnlineStep step) {
            try {
                var charge = limiter.acquire(INTERACTIVE, 900 + OUTPUT_RESERVATION);
                Admission admission = recordAdmission(false);
                schedule(nowMs + ANSWER_MS, () -> {
                    limiter.settle(charge, 1150);
                    recordSettlement(admission, 1150);
                    if (step.stagesRemaining() == 1) {
                        answered++;
                        completedAnswerTimes.add(nowMs - step.submittedAtMs());
                    } else {
                        answer(step.stagesRemaining() - 1, step.submittedAtMs());
                    }
                });
                return true;
            } catch (ModelPriorityLimiter.Limited limited) {
                assertEquals(429, limited.errorCode().httpStatus().value());
                if (trace != null && onlineWait == OnlineWait.IMMEDIATE)
                    trace("online429", 4 - step.stagesRemaining(), limited.block().name());
                return false;
            }
        }

        private Admission recordAdmission(boolean background) {
            if (background) totalBackgroundCalls++;
            else totalOnlineCalls++;
            expireRecordedAdmissions();
            var admission = new Admission(nowMs, background, (background ? videoInputTokens : 900) + OUTPUT_RESERVATION);
            rollingAdmissions.addLast(admission);
            rollingTokens += admission.tokens;
            if (background) backgroundsInWindow++;
            if (nowMs >= trafficEndMs) return admission;
            peakTpm = Math.max(peakTpm, rollingTokens);
            int rollingRpm = rollingAdmissions.size();
            if (rollingRpm > peakRollingRpm) {
                peakRollingRpm = rollingRpm;
                backgroundAtPeakRpm = backgroundsInWindow;
            }
            if (rollingRpm == 60) saturatedMinutes.add(nowMs / 60_000L);
            return admission;
        }

        private void recordSettlement(Admission admission, long actual) {
            // The mock's 1.8 s and 2 s calls both settle inside the rolling minute.
            rollingTokens += actual - admission.tokens;
            admission.tokens = actual;
        }

        private void deferVideo(VideoProgress video) {
            if (retryPolicy == RetryPolicy.FIXED_DELAY) {
                schedule(nowMs + RETRY_DELAY_MS, () -> readyVideos.addLast(video));
            } else if (retryPolicy == RetryPolicy.WINDOW_RELEASE_PER_TASK) {
                schedule(nextQuotaRetryMs(), () -> readyVideos.addLast(video));
            } else {
                quotaWaiting.add(video);
                if (!quotaScanScheduled) scheduleQuotaScan(1);
            }
        }

        private void scheduleQuotaScan(long waitMs) {
            quotaScanScheduled = true;
            long scanAt = (nowMs + Math.max(1, waitMs) + QUOTA_SCAN_MS - 1) / QUOTA_SCAN_MS * QUOTA_SCAN_MS;
            schedule(scanAt, this::scanQuota);
        }

        private void scanQuota() {
            // Mirror the production scan cadence and batch cap, with the real admission preview.
            int size = Math.min(Math.min(QUOTA_BATCH_SIZE, freeWorkers), quotaWaiting.size());
            var window = limiter.backgroundWindow(java.util.Collections.nCopies(size,
                    (long) videoInputTokens + OUTPUT_RESERVATION));
            for (int ready = 0; ready < window.ready(); ready++) {
                readyVideos.addLast(quotaWaiting.remove());
            }
            quotaScanScheduled = false;
            if (!quotaWaiting.isEmpty()) scheduleQuotaScan(Math.min(10_000, window.waitMillis()));
        }

        private long nextQuotaRetryMs() {
            expireRecordedAdmissions();
            Admission oldest = rollingAdmissions.getFirst();
            return Math.max(nowMs + 10_000L, oldest.atMs + RETRY_DELAY_MS);
        }

        private void expireRecordedAdmissions() {
            while (!rollingAdmissions.isEmpty() && nowMs - rollingAdmissions.peekFirst().atMs >= RETRY_DELAY_MS) {
                var expired = rollingAdmissions.removeFirst();
                if (expired.background) backgroundsInWindow--;
                rollingTokens -= expired.tokens;
            }
        }

        private void recordQuotaSample() {
            String reason = "IDLE";
            if (queuedVideos > 0) {
                if (freeWorkers == 0) reason = "WORKERS_BUSY";
                else {
                    try {
                        limiter.check(BACKGROUND, videoInputTokens + OUTPUT_RESERVATION);
                        reason = "READY";
                    } catch (ModelPriorityLimiter.Limited limited) {
                        reason = limited.block().name();
                    }
                }
            }
            trace("sample", 0, reason);
        }

        private void trace(String event, int stage, String reason) {
            expireRecordedAdmissions();
            trace.append(nowMs).append(',').append(event).append(',').append(stage).append(',')
                    .append(rollingAdmissions.size()).append(',').append(backgroundsInWindow).append(',')
                    .append(queuedVideos).append(',').append(freeWorkers).append(',').append(reason).append('\n');
        }

        private void schedule(long atMs, Runnable action) {
            events.add(new Event(atMs, sequence++, action));
        }

        private record Event(long atMs, long sequence, Runnable action) {}
        private record VideoProgress(int id, long submittedAtMs, int remainingStages) {}
        private static class Admission {
            final long atMs;
            final boolean background;
            long tokens;

            Admission(long atMs, boolean background, long tokens) {
                this.atMs = atMs;
                this.background = background;
                this.tokens = tokens;
            }
        }
    }

    @Test
    void tokenPressureAloneProtectsInteractiveRequestsAndAgesEachAttemptIndividually() {
        var now = new AtomicLong();
        var limiter = new ModelPriorityLimiter(100, 1000, .8, .75, 50, now::get);
        var first = limiter.acquire(BACKGROUND, 400);
        now.set(TimeUnit.SECONDS.toNanos(30));
        limiter.acquire(BACKGROUND, 400);
        assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(BACKGROUND, 1));
        limiter.acquire(INTERACTIVE, 200);
        assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(INTERACTIVE, 1));
        now.set(TimeUnit.MINUTES.toNanos(1));
        limiter.settle(first, 1);  // Late callback must not credit the current window.
        assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(INTERACTIVE, 401));
        limiter.acquire(INTERACTIVE, 400);
    }

    @Test
    void reconcilesOnceAndKeepsTheReservationForUnknownUsage() {
        var limiter = new ModelPriorityLimiter(100, 1000, 1, .75, 50);
        var charge = limiter.acquire(BACKGROUND, 800);
        limiter.settle(charge, 0);
        assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(INTERACTIVE, 201));
        limiter.settle(charge, 200);
        limiter.settle(charge, 1);
        limiter.acquire(INTERACTIVE, 800);
        assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(INTERACTIVE, 1));
    }

    @Test
    void largeRequestCannotBorrowBeyondSaturationEvenInAnEmptyWindow() {
        var limiter = new ModelPriorityLimiter(100, 1000, .8, .75, 50);
        assertThrows(IllegalArgumentException.class, () -> limiter.acquire(BACKGROUND, 801));
        limiter.acquire(BACKGROUND, 800);
        limiter.acquire(INTERACTIVE, 200);
    }
}
