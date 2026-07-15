package com.videobrief.worker.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.utils.HashUtils;
import com.videobrief.model.entity.*;
import com.videobrief.model.message.AgentRunMessage;
import com.videobrief.model.vo.VideoBriefArtifactV1;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.*;
import com.videobrief.worker.agent.AgentModels;
import com.videobrief.worker.agent.AgentWorkflowValidator;
import com.videobrief.worker.agent.ArtifactAssembler;
import com.videobrief.worker.provider.AgentModelProvider;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.core.task.AsyncTaskExecutor;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;

import java.time.LocalDateTime;
import java.util.*;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicInteger;

@Service
@Slf4j
@RequiredArgsConstructor
public class AgentWorkflowService {
    private final AgentRunMapper runMapper;
    private final AgentStepMapper stepMapper;
    private final VideoContextSegmentMapper contextMapper;
    private final StructuredArtifactMapper artifactMapper;
    private final VideoSummaryMapper summaryMapper;
    private final AgentModelProvider modelProvider;
    private final AgentWorkflowValidator validator;
    private final ArtifactAssembler artifactAssembler;
    private final CheckpointService checkpointService;
    private final AiCallExecutor aiCallExecutor;
    private final AnalysisProperties properties;
    private final ObjectMapper objectMapper;
    private final RabbitTemplate rabbitTemplate;
    @Qualifier("agentExecutor")
    private final AsyncTaskExecutor agentExecutor;

    public void execute(Long runId, String trigger) {
        AgentRun run = runMapper.selectById(runId);
        if (run == null) {
            log.warn("Ignoring missing agent run: runId={}", runId);
            return;
        }
        String owner = "agent-" + UUID.randomUUID();
        LocalDateTime now = LocalDateTime.now();
        if (runMapper.claimLease(runId, owner, now.plusSeconds(properties.getLeaseSeconds()), now) == 0) {
            log.info("Agent run already owned or completed: runId={}, status={}", runId, run.getStatus());
            return;
        }

        RunStats stats = new RunStats();
        try {
            List<VideoContextSegment> context = contextMapper.selectByFileId(run.getFileId());
            if (context.isEmpty()) throw new IllegalStateException("VideoContext is not ready");
            List<String> requested = read(run.getArtifactTypes(), new TypeReference<>() {});
            String contextVersion = contextVersion(context);
            run.setContextVersion(contextVersion);
            if (run.getMaxReplans() == null) run.setMaxReplans(properties.getMaxReplans());

            runMapper.updatePhase(runId, "PROCESSING", "PLAN", 55, "PENDING", null);
            String planHash = hash(run.getGoalHash(), write(requested), contextVersion,
                    properties.getPipelineVersion(), properties.getPromptVersion(),
                    modelProvider.modelName(), String.valueOf(properties.getMaxPlanSteps()));
            AgentModels.AnalysisPlan plan = checkpointService.load("AGENT", runId, "PLAN", "",
                    planHash, AgentModels.AnalysisPlan.class).orElseGet(() -> {
                AgentModels.AnalysisPlan value = callModel(run, "PLAN", planHash,
                        AgentModels.AnalysisPlan.class,
                        () -> modelProvider.plan(run.getGoal(), requested, context), stats);
                validator.validatePlan(value, requested);
                checkpointService.save("AGENT", runId, "PLAN", "", planHash, value);
                return value;
            });
            validator.validatePlan(plan, requested);

            Map<String, AgentModels.StepOutput> outputs = new LinkedHashMap<>();
            executePlan(run, plan, context, outputs, 0, stats);
            int replans = 0;
            List<String> finalIssues = List.of();
            AgentModels.Critique critique = critique(run, requested, context, outputs, replans, stats);

            while ("REVISE".equals(critique.verdict()) && replans < run.getMaxReplans()) {
                replans++;
                Set<String> redo = new LinkedHashSet<>(critique.redoStepKeys());
                if (redo.isEmpty()) break;
                Map<String, AgentModels.StepOutput> accepted = new LinkedHashMap<>(outputs);
                redo.forEach(accepted::remove);
                String replanHash = hash(run.getGoalHash(), write(plan), write(critique),
                        String.valueOf(replans), contextVersion, properties.getPipelineVersion(),
                        properties.getPromptVersion(), modelProvider.modelName(),
                        String.valueOf(properties.getMaxPlanSteps()));
                int round = replans;
                AgentModels.Critique roundCritique = critique;
                AgentModels.AnalysisPlan currentPlan = plan;
                AgentModels.AnalysisPlan replacement = checkpointService.load("AGENT", runId,
                        "REPLAN", String.valueOf(round), replanHash, AgentModels.AnalysisPlan.class)
                        .orElseGet(() -> {
                            AgentModels.AnalysisPlan value = callModel(run, "REPLAN:" + round, replanHash,
                                    AgentModels.AnalysisPlan.class,
                                    () -> modelProvider.replan(run.getGoal(), currentPlan,
                                            roundCritique, new ArrayList<>(accepted.values())), stats);
                            validator.validatePlan(value, requested, accepted.keySet());
                            checkpointService.save("AGENT", runId, "REPLAN", String.valueOf(round),
                                    replanHash, value);
                            return value;
                        });
                validator.validatePlan(replacement, requested, accepted.keySet());
                executePlan(run, replacement, context, accepted, round, stats);
                outputs = accepted;
                plan = replacement;
                critique = critique(run, requested, context, outputs, round, stats);
            }

            finalIssues = critique.issues();
            if (!"PASS".equals(critique.verdict())) {
                runMapper.finish(runId, "FAILED", "CRITIQUE", 90, replans,
                        stats.calls.get(), stats.reused.get(), "FAIL", contextVersion,
                        String.join("; ", finalIssues));
                return;
            }

            runMapper.updatePhase(runId, "PROCESSING", "PUBLISH", 95, "PASS", null);
            VideoBriefArtifactV1 artifact = artifactAssembler.assemble(runId, run.getFileId(),
                    new ArrayList<>(outputs.values()), "PASS", replans, finalIssues);
            String publishHash = hash(contextVersion, write(artifact), properties.getPipelineVersion());
            Optional<VideoBriefArtifactV1> cachedArtifact = checkpointService.load("AGENT", runId,
                    "PUBLISH", "", publishHash, VideoBriefArtifactV1.class);
            if (cachedArtifact.isPresent()) {
                artifact = cachedArtifact.get();
                stats.reused.incrementAndGet();
            } else {
                checkpointService.save("AGENT", runId, "PUBLISH", "", publishHash, artifact);
            }
            persistArtifact(run, artifact);
            runMapper.finish(runId, "SUCCESS", "DONE", 100, replans,
                    stats.calls.get(), stats.reused.get(), "PASS", contextVersion, null);
            log.info("Agent run completed: runId={}, calls={}, reused={}", runId,
                    stats.calls.get(), stats.reused.get());
        } catch (Exception e) {
            String message = rootMessage(e);
            log.error("Agent run failed: runId={}", runId, e);
            boolean alreadyRetried = trigger != null && trigger.startsWith("RETRY");
            if (alreadyRetried) {
                runMapper.finish(runId, "FAILED", "ERROR", run.getProgress(), run.getReplanCount(),
                        stats.calls.get(), stats.reused.get(), "FAIL", run.getContextVersion(), message);
            } else {
                runMapper.updatePhase(runId, "RETRYING", "ERROR", run.getProgress(), "PENDING", message);
                rabbitTemplate.convertAndSend(VideoAnalysisQueueConfig.EXCHANGE,
                        VideoAnalysisQueueConfig.AGENT_RETRY_ROUTING_KEY,
                        AgentRunMessage.of(runId, "RETRY_1"));
            }
        }
    }

    private void executePlan(AgentRun run, AgentModels.AnalysisPlan plan,
                             List<VideoContextSegment> context,
                             Map<String, AgentModels.StepOutput> outputs,
                             int attemptNo, RunStats stats) {
        runMapper.updatePhase(run.getId(), "PROCESSING", "EXECUTE", 70, "PENDING", null);
        for (List<AgentModels.PlannedStep> wave : validator.executionWaves(plan, outputs.keySet())) {
            List<CompletableFuture<AgentModels.StepOutput>> futures = wave.stream()
                    .filter(step -> !outputs.containsKey(step.stepKey()))
                    .map(step -> CompletableFuture.supplyAsync(() -> executeStep(run, step, context,
                            outputs, attemptNo, stats), agentExecutor)).toList();
            for (CompletableFuture<AgentModels.StepOutput> future : futures) {
                AgentModels.StepOutput output = future.join();
                outputs.put(output.stepKey(), output);
            }
        }
    }

    private AgentModels.StepOutput executeStep(AgentRun run, AgentModels.PlannedStep step,
                                               List<VideoContextSegment> context,
                                               Map<String, AgentModels.StepOutput> outputs,
                                               int attemptNo, RunStats stats) {
        List<AgentModels.StepOutput> dependencies = step.dependencies().stream()
                .map(outputs::get).filter(Objects::nonNull).toList();
        String inputHash = hash(run.getGoalHash(), run.getContextVersion() == null ? "" : run.getContextVersion(),
                write(step), write(dependencies), properties.getPipelineVersion(),
                properties.getPromptVersion(), modelProvider.modelName(), String.valueOf(attemptNo));
        Optional<AgentModels.StepOutput> cached = checkpointService.load("AGENT", run.getId(),
                "EXECUTE_STEP", step.stepKey(), inputHash, AgentModels.StepOutput.class);
        AgentModels.StepOutput output;
        if (cached.isPresent()) {
            output = cached.get();
            stats.reused.incrementAndGet();
        } else {
            output = callModel(run, "EXECUTE_STEP:" + step.stepKey(), inputHash,
                    AgentModels.StepOutput.class,
                    () -> modelProvider.execute(step, run.getGoal(), context, dependencies), stats);
            if (output == null || !step.stepKey().equals(output.stepKey())
                    || !step.stepType().equalsIgnoreCase(output.stepType())) {
                throw new AgentWorkflowValidator.ValidationException("Executor changed step identity");
            }
            checkpointService.save("AGENT", run.getId(), "EXECUTE_STEP", step.stepKey(), inputHash, output);
        }
        persistStep(run.getId(), step, output, inputHash, attemptNo);
        return output;
    }

    private AgentModels.Critique critique(AgentRun run, List<String> requested,
                                           List<VideoContextSegment> context,
                                           Map<String, AgentModels.StepOutput> outputs,
                                           int round, RunStats stats) {
        runMapper.updatePhase(run.getId(), "PROCESSING", "CRITIQUE", 85, "PENDING", null);
        AgentModels.Critique deterministic = validator.deterministicCritique(
                new ArrayList<>(outputs.values()), context, requested);
        if (!"PASS".equals(deterministic.verdict())) return deterministic;
        String inputHash = hash(run.getGoalHash(), write(outputs.values()), String.valueOf(round),
                properties.getPipelineVersion(), properties.getPromptVersion(), modelProvider.modelName());
        Optional<AgentModels.Critique> cached = checkpointService.load("AGENT", run.getId(),
                "CRITIQUE", String.valueOf(round), inputHash, AgentModels.Critique.class);
        if (cached.isPresent()) {
            stats.reused.incrementAndGet();
            return cached.get();
        }
        AgentModels.Critique critique = callModel(run, "CRITIQUE:" + round, inputHash,
                AgentModels.Critique.class,
                () -> modelProvider.critique(run.getGoal(), new ArrayList<>(outputs.values()), context), stats);
        if (critique == null || !Set.of("PASS", "REVISE", "FAIL").contains(critique.verdict())) {
            throw new AgentWorkflowValidator.ValidationException("Critic returned an invalid verdict");
        }
        Set<String> outputKeys = outputs.keySet();
        if (!outputKeys.containsAll(critique.redoStepKeys())) {
            throw new AgentWorkflowValidator.ValidationException("Critic requested unknown step keys");
        }
        checkpointService.save("AGENT", run.getId(), "CRITIQUE", String.valueOf(round), inputHash, critique);
        return critique;
    }

    private void persistStep(Long runId, AgentModels.PlannedStep step, AgentModels.StepOutput output,
                             String inputHash, int attemptNo) {
        AgentStep entity = new AgentStep();
        entity.setRunId(runId);
        entity.setStepKey(step.stepKey());
        entity.setStepType(step.stepType());
        entity.setDependenciesJson(write(step.dependencies()));
        entity.setStatus("SUCCESS");
        entity.setAttemptNo(attemptNo);
        entity.setInputHash(inputHash);
        entity.setOutputJson(write(output));
        entity.setEvidenceIds(write(output.evidenceIds()));
        entity.setGmtCreate(LocalDateTime.now());
        entity.setGmtModified(LocalDateTime.now());
        try { stepMapper.insert(entity); }
        catch (DuplicateKeyException ignored) { }
    }

    private void persistArtifact(AgentRun run, VideoBriefArtifactV1 value) {
        String json = write(value);
        StructuredArtifact entity = artifactMapper.selectByRunAndType(run.getId(), "VIDEO_BRIEF");
        boolean insert = entity == null;
        if (insert) entity = new StructuredArtifact();
        entity.setRunId(run.getId());
        entity.setFileId(run.getFileId());
        entity.setSchemaVersion(value.getSchemaVersion());
        entity.setArtifactType("VIDEO_BRIEF");
        entity.setContentJson(json);
        entity.setContentHash(HashUtils.sha256(json));
        entity.setQualityStatus(value.getQuality().getStatus());
        entity.setGmtModified(LocalDateTime.now());
        if (insert) {
            entity.setGmtCreate(LocalDateTime.now());
            artifactMapper.insert(entity);
        } else artifactMapper.updateById(entity);

        VideoSummary summary = summaryMapper.selectLatestByFileId(run.getFileId());
        boolean insertSummary = summary == null;
        if (insertSummary) summary = new VideoSummary();
        summary.setFileId(run.getFileId());
        summary.setSummary(value.getOverview());
        summary.setKeywords(write(value.getKeyPoints().stream()
                .map(VideoBriefArtifactV1.EvidenceItem::getText).toList()));
        summary.setChapters(write(value.getChapters()));
        summary.setPromptVersion(properties.getPromptVersion());
        summary.setModelName(modelProvider.modelName());
        summary.setGmtModified(LocalDateTime.now());
        if (insertSummary) {
            summary.setGmtCreate(LocalDateTime.now());
            summaryMapper.insert(summary);
        } else summaryMapper.updateById(summary);
    }

    private String contextVersion(List<VideoContextSegment> context) {
        return hash(properties.getPipelineVersion(), write(context.stream()
                .map(VideoContextSegment::getContextHash).toList()));
    }

    private <T> T callModel(AgentRun run, String stageKey, String idempotencyKey, Class<T> type,
                            AiCallExecutor.CheckedSupplier<T> supplier, RunStats stats) {
        AiCallExecutor.CallResult<T> result = aiCallExecutor.execute(
                new AiCallExecutor.CallRequest(run.getId(), null, stageKey, idempotencyKey,
                        modelProvider.providerName(), modelProvider.modelName(), AiCallExecutor.Modality.CHAT),
                type, supplier);
        if (result.reused()) stats.reused.incrementAndGet();
        else stats.calls.addAndGet(result.attempts());
        return result.value();
    }

    private String hash(String... values) { return HashUtils.sha256(String.join("|", values)); }
    private String write(Object value) {
        try { return objectMapper.writeValueAsString(value); }
        catch (Exception e) { throw new IllegalStateException("JSON serialization failed", e); }
    }
    private <T> T read(String value, TypeReference<T> type) {
        try { return objectMapper.readValue(value, type); }
        catch (Exception e) { throw new IllegalStateException("JSON deserialization failed", e); }
    }
    private String rootMessage(Throwable value) {
        Throwable current = value;
        while (current.getCause() != null) current = current.getCause();
        return current.getMessage() == null ? current.getClass().getSimpleName() : current.getMessage();
    }

    private static class RunStats {
        private final AtomicInteger calls = new AtomicInteger();
        private final AtomicInteger reused = new AtomicInteger();
    }
}
