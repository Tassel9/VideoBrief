package com.videobrief.common.policy;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class AgentRequestKeyPolicyTest {
    @Test
    void omittedDefaultsAreGlobalAndOrderIndependent() {
        var omitted = AgentRequestKeyPolicy.normalize(null, null, false);
        var shuffled = AgentRequestKeyPolicy.normalize(null,
                List.of("TIMELINE", "SUMMARY", "ACTION_ITEMS", "CHAPTERS", "KEY_POINTS", "SUMMARY"), false);
        assertTrue(omitted.globalDefault());
        assertTrue(shuffled.globalDefault());
        assertEquals(AgentRequestKeyPolicy.DEFAULT_ARTIFACTS, shuffled.artifactTypes());
    }

    @Test
    void explicitDefaultGoalAndForceArePrivate() {
        assertFalse(AgentRequestKeyPolicy.normalize(AgentRequestKeyPolicy.DEFAULT_GOAL, null, false).globalDefault());
        assertFalse(AgentRequestKeyPolicy.normalize(null, null, true).globalDefault());
    }

    @Test
    void privateKeyIncludesUserIdentity() {
        var request = AgentRequestKeyPolicy.normalize("custom", List.of("SUMMARY"), false);
        String first = AgentRequestKeyPolicy.requestKey(1L, 10L, request, "v2", "mock", null);
        String second = AgentRequestKeyPolicy.requestKey(1L, 11L, request, "v2", "mock", null);
        assertNotEquals(first, second);
    }
}
