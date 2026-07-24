package com.videobrief.service.config;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ConcurrencyDefaultsTest {
    @Test
    void admissionDefaultsMatchOperationalContract() {
        AdmissionProperties properties = new AdmissionProperties();
        assertTrue(properties.shadow());
        assertTrue(properties.isFailClosed());
        assertEquals(3, properties.getMaxNonTerminalPerUser());
        assertEquals(200, properties.getMaxPendingOutbox());
        assertEquals(5000, properties.getSnapshotMaxAgeMs());
    }

    @Test
    void outboxDefaultsLeaveConfirmSafetyMargin() {
        OutboxProperties properties = new OutboxProperties();
        assertEquals(20, properties.getBatchSize());
        assertEquals(4, properties.getPublisherThreads());
        assertEquals(90, properties.getLeaseSeconds());
        assertTrue(properties.getLeaseSeconds() >
                (properties.getBatchSize() / properties.getPublisherThreads())
                        * properties.getConfirmTimeoutSeconds());
    }
}
