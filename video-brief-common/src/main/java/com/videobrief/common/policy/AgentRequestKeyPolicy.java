package com.videobrief.common.policy;

import com.videobrief.common.utils.HashUtils;

import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * Canonical Agent request policy shared by runtime code and Flyway backfills.
 */
public final class AgentRequestKeyPolicy {
    public static final String DEFAULT_GOAL = "生成可追溯的多模态视频简报";
    public static final List<String> DEFAULT_ARTIFACTS =
            List.of("SUMMARY", "CHAPTERS", "KEY_POINTS", "TIMELINE", "ACTION_ITEMS");
    private static final Set<String> ALLOWED_ARTIFACTS = Set.copyOf(DEFAULT_ARTIFACTS);

    private AgentRequestKeyPolicy() {
    }

    public static NormalizedRequest normalize(String requestedGoal,
                                              Collection<String> requestedArtifacts,
                                              boolean force) {
        boolean omittedGoal = requestedGoal == null || requestedGoal.isBlank();
        String goal = omittedGoal ? DEFAULT_GOAL : requestedGoal.trim();
        List<String> artifacts = normalizeArtifacts(requestedArtifacts);
        boolean globalDefault = omittedGoal && artifacts.equals(DEFAULT_ARTIFACTS) && !force;
        return new NormalizedRequest(goal, artifacts,
                globalDefault ? "GLOBAL_DEFAULT" : "PRIVATE", globalDefault);
    }

    public static List<String> normalizeArtifacts(Collection<String> values) {
        if (values == null || values.isEmpty()) {
            return DEFAULT_ARTIFACTS;
        }
        LinkedHashSet<String> normalized = new LinkedHashSet<>();
        for (String value : values) {
            if (value == null || value.isBlank()) {
                continue;
            }
            String artifact = value.trim().toUpperCase(Locale.ROOT);
            if (!ALLOWED_ARTIFACTS.contains(artifact)) {
                throw new IllegalArgumentException("unsupported artifact type: " + value);
            }
            normalized.add(artifact);
        }
        if (normalized.isEmpty()) {
            return DEFAULT_ARTIFACTS;
        }
        List<String> ordered = new ArrayList<>();
        for (String artifact : DEFAULT_ARTIFACTS) {
            if (normalized.contains(artifact)) {
                ordered.add(artifact);
            }
        }
        return List.copyOf(ordered);
    }

    public static String requestKey(Long fileId,
                                    Long requestUserId,
                                    NormalizedRequest request,
                                    String pipelineVersion,
                                    String modelProfile,
                                    String forceNonce) {
        String scope = request.globalDefault()
                ? "GLOBAL_DEFAULT"
                : "PRIVATE:" + requestUserId;
        String seed = requestKeySeed(fileId, scope, request.goal(), request.artifactTypes(),
                pipelineVersion, modelProfile);
        return HashUtils.sha256(forceNonce == null ? seed : seed + "|" + forceNonce);
    }

    public static String legacyGlobalRequestKey(Long fileId,
                                                String goal,
                                                Collection<String> artifacts,
                                                String pipelineVersion,
                                                String modelProfile) {
        return HashUtils.sha256(requestKeySeed(fileId, "GLOBAL_DEFAULT", goal,
                normalizeArtifacts(artifacts), pipelineVersion, modelProfile));
    }

    public static String legacyPrivateRequestKey(Long requestUserId, String oldRequestKey) {
        return HashUtils.sha256("legacy-private|" + requestUserId + "|" + oldRequestKey);
    }

    private static String requestKeySeed(Long fileId,
                                         String scope,
                                         String goal,
                                         Collection<String> artifacts,
                                         String pipelineVersion,
                                         String modelProfile) {
        return fileId + "|" + scope + "|" + goal + "|" + String.join(",", artifacts)
                + "|" + pipelineVersion + "|" + modelProfile;
    }

    public record NormalizedRequest(String goal,
                                    List<String> artifactTypes,
                                    String visibility,
                                    boolean globalDefault) {
    }
}
