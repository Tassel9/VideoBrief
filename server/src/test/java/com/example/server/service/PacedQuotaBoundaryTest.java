package com.example.server.service;

import org.junit.jupiter.api.Test;

import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

import static com.example.server.service.ModelPriorityLimiter.Priority.BACKGROUND;
import static com.example.server.service.ModelPriorityLimiter.Priority.INTERACTIVE;
import static org.junit.jupiter.api.Assertions.*;

class PacedQuotaBoundaryTest {
    private final AtomicLong ms = new AtomicLong();
    private final ModelPriorityLimiter limiter = new ModelPriorityLimiter(60, 120_000, .8, .75, 2048,
            () -> TimeUnit.MILLISECONDS.toNanos(ms.get()), true);

    @Test
    void backgroundPreviewAndActualPacingAgree() {
        var batch = java.util.Collections.nCopies(6, 100L);
        assertEquals(5, limiter.backgroundWindow(batch).ready());
        for (int i = 0; i < 5; i++) limiter.acquire(BACKGROUND, 100);
        ms.set(4900);
        assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(BACKGROUND, 100));
        assertEquals(new ModelPriorityLimiter.BackgroundWindow(0, 100), limiter.backgroundWindow(batch));
        ms.set(5000);
        assertEquals(5, limiter.backgroundWindow(batch).ready());
        limiter.acquire(BACKGROUND, 100);
    }

    @Test
    void newVideoYieldsTwoSlotsAndRechecksTheMinuteBudgetOnWakeup() {
        for (int i = 0; i < 3; i++) limiter.acquire(BACKGROUND, 100, true);
        ms.set(2000);
        var pacing = assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.check(BACKGROUND, 100, true));
        assertEquals(3000, pacing.pacingWaitMs());
        limiter.acquire(BACKGROUND, 100, false);
        limiter.acquire(BACKGROUND, 100, false);
        for (int i = 0; i < 55; i++) limiter.acquire(INTERACTIVE, 100);
        ms.set(5000);
        var full = assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(BACKGROUND, 100, false));
        assertEquals(ModelPriorityLimiter.QuotaBlock.MODEL_RPM, full.block());
        assertEquals(0, full.pacingWaitMs());
    }

    @Test
    void onlineCanUseTheFullRpmAndTpmIncludingAnIndividuallyLargePrompt() {
        limiter.settle(limiter.acquire(INTERACTIVE, 110_000), 110_000);
        for (int i = 1; i < 60; i++) limiter.acquire(INTERACTIVE, 100);
        assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(INTERACTIVE, 1));
        ms.set(60_000);
        limiter.acquire(INTERACTIVE, 120_000);
        assertThrows(ModelPriorityLimiter.Limited.class, () -> limiter.acquire(INTERACTIVE, 1));
    }

    @Test
    void holdTimeEndsAtSettlementOrAtWindowExpiry() {
        var charge = limiter.acquire(INTERACTIVE, 2000);
        ms.set(1800);
        assertEquals(1800, limiter.settle(charge, 1150));
        assertEquals(60_000, limiter.settle(limiter.acquire(BACKGROUND, 2000), 0));
        var late = limiter.acquire(INTERACTIVE, 2000);
        ms.addAndGet(75_000);
        assertEquals(60_000, limiter.settle(late, 1150));
    }

}
