package com.videobrief.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.exception.BizException;
import com.videobrief.common.utils.HashUtils;
import com.videobrief.model.dto.AnalysisCreateDTO;
import com.videobrief.model.entity.*;
import com.videobrief.model.message.AgentRunMessage;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.model.vo.*;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.*;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.LocalDateTime;
import java.util.*;

@Service
@Slf4j
@RequiredArgsConstructor
public class AgentAnalysisService {
    public static final String DEFAULT_GOAL = "生成可追溯的多模态视频简报";
    public static final List<String> DEFAULT_ARTIFACTS =
            List.of("SUMMARY", "CHAPTERS", "KEY_POINTS", "TIMELINE", "ACTION_ITEMS");
    private static final Set<String> ALLOWED_ARTIFACTS = new HashSet<>(DEFAULT_ARTIFACTS);

    private final UserVideoMapper userVideoMapper;
    private final VideoAnalysisTaskMapper taskMapper;
    private final AgentRunMapper runMapper;
    private final StructuredArtifactMapper artifactMapper;
    private final VideoContextSegmentMapper contextMapper;
    private final ObjectMapper objectMapper;
    private final AnalysisProperties properties;
    private final TransactionTemplate transactionTemplate;
    private final ObjectProvider<RabbitTemplate> rabbitTemplateProvider;

    public AnalysisCreateVO createAnalysis(Long userId, Long userVideoId, AnalysisCreateDTO request) {
        UserVideo video = requireOwnedVideo(userId, userVideoId);
        VideoAnalysisTask parseTask = taskMapper.selectByFileId(video.getFileId());
        if (parseTask == null) throw new BizException("解析任务不存在");

        boolean defaultGoal = request == null || request.getGoal() == null || request.getGoal().isBlank();
        String goal = defaultGoal ? DEFAULT_GOAL : request.getGoal().trim();
        List<String> artifactTypes = normalizeArtifactTypes(request != null ? request.getArtifactTypes() : null);
        boolean force = request != null && Boolean.TRUE.equals(request.getForce());
        String visibility = defaultGoal && artifactTypes.equals(DEFAULT_ARTIFACTS) ? "GLOBAL_DEFAULT" : "USER:" + userId;
        String requestKeySeed = video.getFileId() + "|" + visibility + "|" + goal + "|"
                + String.join(",", artifactTypes) + "|" + properties.getPipelineVersion() + "|"
                + properties.getModelProfile();
        String requestKey = HashUtils.sha256(requestKeySeed + (force ? "|" + UUID.randomUUID() : ""));

        if (!force) {
            AgentRun existing = runMapper.selectByRequestKey(requestKey);
            if (existing != null) return toCreateVO(existing, parseTask.getId(), true);
        }

        AgentRun run = new AgentRun();
        run.setFileId(video.getFileId());
        run.setUserVideoId(userVideoId);
        run.setRequestUserId(userId);
        run.setGoal(goal);
        run.setGoalHash(HashUtils.sha256(goal));
        run.setArtifactTypes(toJson(artifactTypes));
        run.setRequestKey(requestKey);
        boolean contextReady = "SUCCESS".equals(parseTask.getStatus()) && !contextMapper.selectByFileId(video.getFileId()).isEmpty();
        run.setStatus(contextReady ? "WAITING" : "WAITING_CONTEXT");
        run.setCurrentPhase(contextReady ? "PLAN" : "CONTEXT");
        run.setProgress(contextReady ? 50 : 0);
        run.setReplanCount(0);
        run.setMaxReplans(properties.getMaxReplans());
        run.setModelCallCount(0);
        run.setReusedCallCount(0);
        run.setQualityStatus("PENDING");
        run.setPipelineVersion(properties.getPipelineVersion());
        run.setModelProfile(properties.getModelProfile());
        run.setVersion(0);
        run.setGmtCreate(LocalDateTime.now());
        run.setGmtModified(LocalDateTime.now());

        try {
            transactionTemplate.executeWithoutResult(status -> runMapper.insert(run));
        } catch (DuplicateKeyException e) {
            AgentRun existing = runMapper.selectByRequestKey(requestKey);
            if (existing != null) return toCreateVO(existing, parseTask.getId(), true);
            throw e;
        }
        if (contextReady) publishAgentRun(run.getId(), "API_CREATE");
        else publishParseTask(parseTask.getId());
        return toCreateVO(run, parseTask.getId(), false);
    }

    public AnalysisCreateVO ensureDefaultRunForTask(Long taskId) {
        VideoAnalysisTask task = taskMapper.selectById(taskId);
        if (task == null) throw new BizException("解析任务不存在");
        UserVideo userVideo = userVideoMapper.selectById(task.getUserVideoId());
        if (userVideo == null) throw new BizException("用户视频不存在");
        return createAnalysis(userVideo.getUserId(), userVideo.getId(), new AnalysisCreateDTO());
    }

    public void publishWaitingRuns(Long fileId) {
        for (AgentRun run : runMapper.selectWaitingByFileId(fileId)) {
            run.setStatus("WAITING");
            run.setCurrentPhase("PLAN");
            run.setProgress(50);
            run.setGmtModified(LocalDateTime.now());
            runMapper.updateById(run);
            publishAgentRun(run.getId(), "CONTEXT_READY");
        }
    }

    public AnalysisRunVO getRun(Long userId, Long userVideoId, Long runId) {
        return toRunVO(requireRun(userId, userVideoId, runId));
    }

    public VideoBriefArtifactV1 getArtifact(Long userId, Long userVideoId, Long runId) {
        requireRun(userId, userVideoId, runId);
        StructuredArtifact artifact = artifactMapper.selectLatestByRunId(runId);
        if (artifact == null) throw new BizException("结构化产物尚未生成");
        try {
            return objectMapper.readValue(artifact.getContentJson(), VideoBriefArtifactV1.class);
        } catch (Exception e) {
            throw new BizException("结构化产物无法解析");
        }
    }

    public List<VideoContextVO> getContext(Long userId, Long userVideoId, long startMs, long endMs) {
        UserVideo video = requireOwnedVideo(userId, userVideoId);
        if (startMs < 0 || endMs < startMs) throw new BizException("时间范围不合法");
        return contextMapper.selectRange(video.getFileId(), startMs, endMs).stream().map(this::toContextVO).toList();
    }

    public void retry(Long userId, Long userVideoId, Long runId) {
        AgentRun run = requireRun(userId, userVideoId, runId);
        if (!Set.of("FAILED", "RETRYING").contains(run.getStatus())) {
            throw new BizException("只有失败或等待重试的分析可恢复");
        }
        run.setStatus("WAITING");
        run.setErrorMsg(null);
        run.setGmtModified(LocalDateTime.now());
        runMapper.updateById(run);
        if (contextMapper.selectByFileId(run.getFileId()).isEmpty()) {
            VideoAnalysisTask task = taskMapper.selectByFileId(run.getFileId());
            if (task != null) publishParseTask(task.getId());
        } else {
            publishAgentRun(runId, "MANUAL_RETRY");
        }
    }

    private AgentRun requireRun(Long userId, Long userVideoId, Long runId) {
        UserVideo video = requireOwnedVideo(userId, userVideoId);
        AgentRun run = runMapper.selectById(runId);
        if (run == null || !video.getFileId().equals(run.getFileId())) throw new BizException("分析运行不存在");
        return run;
    }

    private UserVideo requireOwnedVideo(Long userId, Long userVideoId) {
        UserVideo video = userVideoMapper.selectById(userVideoId);
        if (video == null) throw new BizException("视频不存在");
        if (!video.getUserId().equals(userId)) throw new BizException(403, "无权访问该视频");
        return video;
    }

    private List<String> normalizeArtifactTypes(List<String> values) {
        if (values == null || values.isEmpty()) return DEFAULT_ARTIFACTS;
        List<String> normalized = values.stream().filter(Objects::nonNull)
                .map(v -> v.trim().toUpperCase(Locale.ROOT)).distinct().sorted().toList();
        if (normalized.isEmpty() || !ALLOWED_ARTIFACTS.containsAll(normalized)) {
            throw new BizException("artifactTypes 包含不支持的类型");
        }
        return normalized;
    }

    private void publishParseTask(Long taskId) {
        RabbitTemplate template = rabbitTemplateProvider.getIfAvailable();
        VideoAnalysisTask task = taskMapper.selectById(taskId);
        if (template != null) template.convertAndSend(VideoAnalysisQueueConfig.EXCHANGE,
                VideoAnalysisQueueConfig.ROUTING_KEY,
                VideoParseRequestedV2.of(taskId, task != null ? task.getFileId() : null, "ANALYSIS_REQUEST"));
    }

    private void publishAgentRun(Long runId, String trigger) {
        RabbitTemplate template = rabbitTemplateProvider.getIfAvailable();
        if (template != null) template.convertAndSend(VideoAnalysisQueueConfig.EXCHANGE,
                VideoAnalysisQueueConfig.AGENT_ROUTING_KEY, AgentRunMessage.of(runId, trigger));
    }

    private AnalysisCreateVO toCreateVO(AgentRun run, Long taskId, boolean reused) {
        return AnalysisCreateVO.builder().runId(run.getId()).status(run.getStatus())
                .parseTaskId(taskId).reused(reused).build();
    }

    private AnalysisRunVO toRunVO(AgentRun run) {
        return AnalysisRunVO.builder().runId(run.getId()).fileId(run.getFileId()).status(run.getStatus())
                .currentPhase(run.getCurrentPhase()).progress(run.getProgress())
                .replanCount(run.getReplanCount()).maxReplans(run.getMaxReplans())
                .modelCallCount(run.getModelCallCount()).reusedCallCount(run.getReusedCallCount())
                .qualityStatus(run.getQualityStatus()).errorMsg(run.getErrorMsg())
                .gmtCreate(run.getGmtCreate()).gmtModified(run.getGmtModified()).build();
    }

    private VideoContextVO toContextVO(VideoContextSegment segment) {
        List<String> evidence = Collections.emptyList();
        try { evidence = objectMapper.readValue(segment.getEvidenceIds(), new TypeReference<>() {}); }
        catch (Exception ignored) { log.warn("Invalid evidence JSON for context segment {}", segment.getId()); }
        return VideoContextVO.builder().segmentIndex(segment.getSegmentIndex()).startMs(segment.getStartMs())
                .endMs(segment.getEndMs()).transcript(segment.getTranscript()).ocrText(segment.getOcrText())
                .evidenceIds(evidence).contextHash(segment.getContextHash()).build();
    }

    private String toJson(Object value) {
        try { return objectMapper.writeValueAsString(value); }
        catch (Exception e) { throw new IllegalStateException("JSON serialization failed", e); }
    }
}
