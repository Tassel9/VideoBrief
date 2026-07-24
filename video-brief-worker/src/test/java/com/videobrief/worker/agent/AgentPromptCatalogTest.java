package com.videobrief.worker.agent;

import org.junit.jupiter.api.Test;

import java.util.Arrays;
import java.util.Set;
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class AgentPromptCatalogTest {

    @Test
    void everyRoleHasAnIndependentVersionedPrompt() {
        Set<String> versions = Arrays.stream(AgentPromptCatalog.Role.values())
                .map(AgentPromptCatalog::get)
                .peek(prompt -> {
                    assertTrue(prompt.version().matches("[a-z]+-v\\d+\\.\\d+\\.\\d+"));
                    assertTrue(prompt.systemPrompt().length() > 100);
                })
                .map(AgentPromptCatalog.PromptSpec::version)
                .collect(Collectors.toSet());

        assertEquals(AgentPromptCatalog.Role.values().length, versions.size());
    }
}
