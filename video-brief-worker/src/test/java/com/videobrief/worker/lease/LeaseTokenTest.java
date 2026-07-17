package com.videobrief.worker.lease;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertThrows;

class LeaseTokenTest {
    @Test
    void lostLeaseRejectsAllLaterWrites() {
        LeaseToken token = new LeaseToken(LeaseToken.Scope.AGENT, 1L, "old-worker", 4);
        token.markLost();
        assertThrows(LeaseLostException.class, token::ensureOwned);
    }
}
