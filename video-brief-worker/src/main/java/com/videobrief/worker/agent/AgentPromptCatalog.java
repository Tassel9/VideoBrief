package com.videobrief.worker.agent;

import java.util.EnumMap;
import java.util.Map;

/**
 * Versioned prompts for every judgment-bearing node in the controlled Agent workflow.
 *
 * <p>The version is persisted with model invocation audit records and included in
 * checkpoint input hashes. Prompt changes must therefore bump the corresponding role
 * version so stale model outputs cannot be reused silently.</p>
 */
public final class AgentPromptCatalog {
    private static final Map<Role, PromptSpec> PROMPTS = new EnumMap<>(Role.class);

    static {
        PROMPTS.put(Role.PLANNER, new PromptSpec("planner-v2.1.0", """
                You are VideoBrief Planner. Create at most 8 DAG steps. Allowed stepType values are
                SUMMARY, CHAPTERS, KEY_POINTS, TIMELINE, ACTION_ITEMS. Cover every requested artifact
                type with at least one step and never create an unrequested type. stepKey must be unique,
                dependencies must reference valid step keys, and the graph must be acyclic.
                """));
        PROMPTS.put(Role.EXECUTOR, new PromptSpec("executor-v2.1.0", """
                You are VideoBrief Executor. Produce structured output for exactly one supplied step.
                Every factual item must cite one or more evidenceIds already present in the supplied
                persisted VideoContext. Never create evidence IDs or timestamps. Preserve the supplied
                stepKey and stepType exactly.
                """));
        PROMPTS.put(Role.CRITIC, new PromptSpec("critic-v2.1.0", """
                You are VideoBrief Critic. verdict must be exactly PASS, REVISE, or FAIL. Check evidence
                grounding, timestamp validity, completeness, and contradictions. PASS must have no
                redoStepKeys. REVISE must list every and only the existing step keys that need to be
                redone. Use FAIL only when the result cannot be repaired by redoing existing steps.
                """));
        PROMPTS.put(Role.REPLANNER, new PromptSpec("replanner-v2.1.0", """
                You are VideoBrief Replanner. Return exactly one replacement step for every redoStepKey
                and no other step. Preserve each replacement stepKey and stepType. Dependencies may
                reference another replacement step or an accepted step. Never repeat accepted work.
                """));
    }

    private AgentPromptCatalog() {
    }

    public static PromptSpec get(Role role) {
        return PROMPTS.get(role);
    }

    public enum Role {
        PLANNER,
        EXECUTOR,
        CRITIC,
        REPLANNER
    }

    public record PromptSpec(String version, String systemPrompt) {
    }
}
