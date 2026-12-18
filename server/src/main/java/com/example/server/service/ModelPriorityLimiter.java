package com.example.server.service;

import com.example.server.common.ErrorCode;
import com.example.server.exception.BusinessException;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.util.ArrayDeque;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;
import java.util.function.Supplier;

/** Admission for one model deployment in one JVM. Each accepted attempt ages out after 60 seconds. */
@Component
public class ModelPriorityLimiter {
    public enum Priority { INTERACTIVE, BACKGROUND }
    enum QuotaBlock { MODEL_RPM, MODEL_TPM, PRIORITY_RPM, PRIORITY_TPM, BACKGROUND_PACING }
    private static final ThreadLocal<Priority> PRIORITY = new ThreadLocal<>();
    private static final long WINDOW = TimeUnit.MINUTES.toNanos(1);
    private final int rpm;
    private final long tpm;
    private final double threshold;
    private final double interactiveShare;
    private final int outputTokens;
    private final LongSupplier clock;
    private final boolean paced;
    private static final long PACE_WINDOW = TimeUnit.SECONDS.toNanos(5);
    private static final long RECENT_ONLINE = TimeUnit.SECONDS.toNanos(20);
    private long lastOnline;
    private boolean seenOnline;
    private int onlineInFlight;
    private final ArrayDeque<Charge> calls = new ArrayDeque<>();
    private long tokens;
    private int interactiveCalls;
    private long interactiveTokens;

    @Autowired
    public ModelPriorityLimiter(@Value("${ai.priority.rpm:60}") int rpm,
            @Value("${ai.priority.tpm:120000}") long tpm,
            @Value("${ai.priority.saturation:0.80}") double threshold,
            @Value("${ai.priority.interactive-share:0.75}") double interactiveShare,
            @Value("${ai.priority.max-output-tokens:2048}") int outputTokens,
            @Value("${ai.priority.paced:false}") boolean paced) {
        this(rpm, tpm, threshold, interactiveShare, outputTokens, System::nanoTime, paced);
    }

    public ModelPriorityLimiter(int rpm, long tpm, double threshold, double interactiveShare, int outputTokens) {
        this(rpm, tpm, threshold, interactiveShare, outputTokens, System::nanoTime);
    }

    ModelPriorityLimiter(int rpm, long tpm, double threshold, double interactiveShare,
                         int outputTokens, LongSupplier clock) {
        this(rpm, tpm, threshold, interactiveShare, outputTokens, clock, false);
    }

    ModelPriorityLimiter(int rpm, long tpm, double threshold, double interactiveShare,
                         int outputTokens, LongSupplier clock, boolean paced) {
        if (rpm < 2 || tpm <= outputTokens || outputTokens < 1
                || !(threshold > 0 && threshold <= 1) || !(interactiveShare > 0 && interactiveShare < 1)) {
            throw new IllegalArgumentException("模型优先级配额配置无效");
        }
        this.rpm = rpm;
        this.tpm = tpm;
        this.threshold = threshold;
        this.interactiveShare = interactiveShare;
        this.outputTokens = outputTokens;
        this.clock = clock;
        this.paced = paced;
    }

    public static <T> T interactive(Supplier<T> action) {
        Priority previous = PRIORITY.get();
        PRIORITY.set(Priority.INTERACTIVE);
        try {
            return action.get();
        } finally {
            if (previous == null) PRIORITY.remove();
            else PRIORITY.set(previous);
        }
    }

    public static Priority currentPriority() {
        return PRIORITY.get() == Priority.INTERACTIVE ? Priority.INTERACTIVE : Priority.BACKGROUND;
    }

    public int outputTokens() { return outputTokens; }

    public static final class Limited extends BusinessException {
        private final Long tokenEstimate;
        private final QuotaBlock block;
        private final long pacingWaitMs;

        public Limited() { this(ErrorCode.RATE_LIMITED, "模型当前额度已满，请稍后重试", null, null, 0); }

        private Limited(long tokenEstimate, QuotaBlock block, long pacingWaitMs) {
            this(ErrorCode.RATE_LIMITED, "模型当前额度已满，请稍后重试", tokenEstimate, block, pacingWaitMs);
        }

        private Limited(ErrorCode code, String message, Long tokenEstimate, QuotaBlock block, long pacingWaitMs) {
            super(code, message);
            this.tokenEstimate = tokenEstimate;
            this.block = block;
            this.pacingWaitMs = pacingWaitMs;
        }

        Long tokenEstimate() { return tokenEstimate; }
        public long pacingWaitMs() { return pacingWaitMs; }
        QuotaBlock block() { return block; }

        public static Limited executorBusy() {
            return new Limited(ErrorCode.SERVICE_UNAVAILABLE, "模型执行线程繁忙，请稍后重试", null, null, 0);
        }
    }

    public static final class Charge {
        private final long at;
        private final boolean interactive;
        private long tokens;
        private boolean settled;
        private long holdMs = TimeUnit.NANOSECONDS.toMillis(WINDOW);
        private boolean finished;

        private Charge(long at, boolean interactive, long tokens) {
            this.at = at;
            this.interactive = interactive;
            this.tokens = tokens;
        }
    }

    // Fast refusal before entering the executor. The worker checks again and charges atomically.
    public void check(Priority priority, long estimate) {
        check(priority, estimate, false);
    }

    public synchronized void check(Priority priority, long estimate, boolean startingVideo) {
        long now = clock.getAsLong();
        expire(now);
        validate(priority == Priority.INTERACTIVE, estimate, now, startingVideo);
    }

    public Charge acquire(Priority priority, long estimate) {
        return acquire(priority, estimate, false);
    }

    public synchronized Charge acquire(Priority priority, long estimate, boolean startingVideo) {
        long now = clock.getAsLong();
        expire(now);
        boolean interactive = priority == Priority.INTERACTIVE;
        validate(interactive, estimate, now, startingVideo);
        Charge charge = new Charge(now, interactive, estimate);
        calls.addLast(charge);
        tokens += estimate;
        if (interactive) {
            onlineInFlight++;
            interactiveCalls++;
            interactiveTokens += estimate;
        }
        return charge;
    }

    private void validate(boolean interactive, long estimate, long now, boolean startingVideo) {
        if (estimate <= 0 || estimate > tpm) throw new IllegalArgumentException("单次请求超过模型 Token 配额");
        if ((!paced || !interactive) && estimate > tpm * threshold && estimate > classTokenLimit(interactive)) {
            throw new IllegalArgumentException("单次请求超过该优先级可用 Token 配额");
        }
        if (paced && interactive) {
            seenOnline = true;
            lastOnline = now;
        }
        QuotaBlock block = blockedBy(interactive, estimate, usage(interactive), now);
        if (block != null) throw new Limited(estimate, block, 0);
        if (paced && !interactive) {
            long nanos = pacingDelay(now, 0, startingVideo);
            if (nanos > 0) throw new Limited(estimate, QuotaBlock.BACKGROUND_PACING,
                    TimeUnit.NANOSECONDS.toMillis(nanos + 999_999));
        }
    }

    private QuotaBlock blockedBy(boolean interactive, long estimate, Usage usage, long now) {
        int nextCalls = usage.calls() + 1;
        if (nextCalls > rpm) return QuotaBlock.MODEL_RPM;
        if (estimate > tpm - usage.tokens()) return QuotaBlock.MODEL_TPM;
        long nextTokens = usage.tokens() + estimate;
        if (paced) return interactive ? null : pacedBackgroundBlock(usage, estimate, now);
        // An oversized request must not consume another class's headroom by crossing the threshold in one step.
        if (nextCalls <= rpm * threshold && nextTokens <= tpm * threshold) return null;
        if (usage.classCalls() + 1 > Math.max(1, Math.round(rpm * share(interactive)))) return QuotaBlock.PRIORITY_RPM;
        if (estimate > classTokenLimit(interactive) - usage.classTokens()) return QuotaBlock.PRIORITY_TPM;
        return null;
    }

    private QuotaBlock pacedBackgroundBlock(Usage usage, long estimate, long now) {
        // At 60 RPM, keep 6 unused calls in quiet windows and 8 during online activity.
        // In active windows the online class can use at least 24 calls, including calls already made.
        boolean active = onlineInFlight > 0 || (seenOnline && now - lastOnline < RECENT_ONLINE);
        int burstMargin = Math.max(1, (int) Math.round(rpm * (active ? 8.0 : 6.0) / 60));
        int onlineReserve = Math.max(1, (int) Math.round(rpm * .40));
        if (usage.calls() + 1 > rpm - burstMargin || (active && usage.classCalls() + 1 > rpm - onlineReserve)) {
            return QuotaBlock.PRIORITY_RPM;
        }
        if (usage.tokens() + estimate > tpm * threshold && estimate > classTokenLimit(false) - usage.classTokens()) {
            return QuotaBlock.PRIORITY_TPM;
        }
        return null;
    }

    private long pacingDelay(long now, int previewed, boolean startingVideo) {
        int limit = Math.max(1, rpm / 12);
        // At 60 RPM a new video can take one of the first three slots; a continuation can take any of the five.
        if (startingVideo) limit = Math.max(1, (limit * 3 + 4) / 5);
        if (previewed >= limit) return PACE_WINDOW;
        int recentBackground = previewed;
        var it = calls.descendingIterator();
        while (it.hasNext()) {
            Charge charge = it.next();
            if (now - charge.at >= PACE_WINDOW) break;
            if (!charge.interactive) {
                recentBackground++;
                if (recentBackground >= limit) return PACE_WINDOW - (now - charge.at);
            }
        }
        return 0;
    }

    private double share(boolean interactive) { return interactive ? interactiveShare : 1 - interactiveShare; }

    private long classTokenLimit(boolean interactive) { return Math.max(1, Math.round(tpm * share(interactive))); }

    private Usage usage(boolean interactive) {
        return interactive
                ? new Usage(calls.size(), tokens, interactiveCalls, interactiveTokens)
                : new Usage(calls.size(), tokens, calls.size() - interactiveCalls, tokens - interactiveTokens);
    }

    record BackgroundWindow(int ready, long waitMillis) {}

    /** Preview a FIFO prefix without charging. Each actual model call still admits atomically. */
    synchronized BackgroundWindow backgroundWindow(List<Long> estimates) {
        long now = clock.getAsLong();
        expire(now);
        Usage predicted = usage(false);
        int ready = 0;
        for (long estimate : estimates) {
            // A stored estimate may no longer fit a new configuration. The consumer recalculates it.
            if (estimate <= 0 || estimate > tpm
                    || (estimate > tpm * threshold && estimate > classTokenLimit(false))) {
                return new BackgroundWindow(ready + 1, 0);
            }
            if (blockedBy(false, estimate, predicted, now) != null || (paced && pacingDelay(now, ready, false) > 0)) {
                if (ready > 0) break;
                if (paced) return new BackgroundWindow(0, nextPacedCheckMs(now));
                for (Charge charge : calls) {
                    predicted = predicted.without(charge);
                    if (blockedBy(false, estimate, predicted, now) == null) {
                        long remaining = WINDOW - (now - charge.at);
                        return new BackgroundWindow(0, (remaining + 999_999L) / 1_000_000L);
                    }
                }
                throw new IllegalStateException("有效的模型请求应能在窗口清空后获得额度");
            }
            ready++;
            predicted = predicted.withBackground(estimate);
        }
        return new BackgroundWindow(ready, 0);
    }

    // The dispatcher may check again when any of the three windows changes.
    private long nextPacedCheckMs(long now) {
        long wait = WINDOW - (now - calls.getFirst().at);
        if (seenOnline && onlineInFlight == 0 && now - lastOnline < RECENT_ONLINE) {
            wait = Math.min(wait, RECENT_ONLINE - (now - lastOnline));
        }
        for (Charge charge : calls) {
            long age = now - charge.at;
            if (!charge.interactive && age < PACE_WINDOW) {
                wait = Math.min(wait, PACE_WINDOW - age);
                break;
            }
        }
        return TimeUnit.NANOSECONDS.toMillis(wait + 999_999L);
    }

    private record Usage(int calls, long tokens, int classCalls, long classTokens) {
        Usage withBackground(long estimate) {
            return new Usage(calls + 1, tokens + estimate, classCalls + 1, classTokens + estimate);
        }

        Usage without(Charge charge) {
            return charge.interactive
                    ? new Usage(calls - 1, tokens - charge.tokens, classCalls, classTokens)
                    : new Usage(calls - 1, tokens - charge.tokens, classCalls - 1, classTokens - charge.tokens);
        }
    }

    /** Milliseconds that the original estimate occupies the rolling window. Missing usage ages out normally. */
    public synchronized long settle(Charge charge, long actual) {
        long now = clock.getAsLong();
        expire(now);
        if (!charge.finished) {
            charge.finished = true;
            if (charge.interactive) onlineInFlight--;
        }
        if (actual <= 0 || charge.settled || now - charge.at >= WINDOW) return charge.holdMs;
        long delta = actual - charge.tokens;
        tokens += delta;
        if (charge.interactive) interactiveTokens += delta;
        charge.tokens = actual;
        charge.settled = true;
        charge.holdMs = TimeUnit.NANOSECONDS.toMillis(now - charge.at);
        return charge.holdMs;
    }

    private void expire(long now) {
        while (!calls.isEmpty() && now - calls.peekFirst().at >= WINDOW) {
            Charge old = calls.removeFirst();
            tokens -= old.tokens;
            if (old.interactive) {
                interactiveCalls--;
                interactiveTokens -= old.tokens;
            }
        }
    }
}
