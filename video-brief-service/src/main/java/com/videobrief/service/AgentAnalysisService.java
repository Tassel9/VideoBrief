package com.videobrief.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.exception.AdmissionException;
import com.videobrief.common.exception.BizException;
import com.videobrief.common.policy.AgentRequestKeyPolicy;
import com.videobrief.common.utils.HashUtils;
import com.videobrief.model.dto.AnalysisCreateDTO;
import com.videobrief.model.entity.*;
import com.videobrief.model.vo.*;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.AdmissionProperties;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.*;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import org.redisson.api.RLock;
import org.redisson.api.RedissonClient;

import java.time.LocalDateTime;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

@Service
@Slf4j
@RequiredArgsConstructor
public class AgentAnalysisService {
    public static final String DEFAULT_GOAL = AgentRequestKeyPolicy.DEFAULT_GOAL;
    public static final List<String> DEFAULT_ARTIFACTS = AgentRequestKeyPolicy.DEFAULT_ARTIFACTS;
    private static final Pattern IDEMPOTENCY_KEY_PATTERN = Pattern.compile("[\\x21-\\x7E]{8,128}");

    private final UserVideoMapper userVideoMapper;
    private final VideoAnalysisTaskMapper taskMapper;
    private final AgentRunMapper runMapper;
    private final StructuredArtifactMapper artifactMapper;
    private final VideoContextSegmentMapper contextMapper;
    private final ObjectMapper objectMapper;
    private final AnalysisProperties properties;
    private final TransactionTemplate transactionTemplate;
    private final OutboxService outboxService;
    private final RedissonClient redissonClient;
    private final AdmissionProperties admissionProperties;
    private final AnalysisAdmissionService admissionService;
    private final AnalysisMetrics analysisMetrics;

    public AnalysisCreateVO createAnalysis(Long userId, Long userVideoId, AnalysisCreateDTO request) {
        return createAnalysis(userId, userVideoId, request, null);
    }

    public AnalysisCreateVO createAnalysis(Long userId, Long userVideoId, AnalysisCreateDTO request,
                                           String idempotencyKey) {
        try {
            AnalysisCreateVO result = createAnalysis(userId, userVideoId, request, idempotencyKey, false);
            analysisMetrics.recordCreate(Boolean.TRUE.equals(result.getReused()) ? "reused" : "created");
            return result;
        } catch (AdmissionException e) {
            analysisMetrics.recordCreate("rejected_" + e.getReason());
            throw e;
        }
    }

    private AnalysisCreateVO createAnalysis(Long userId, Long userVideoId, AnalysisCreateDTO request,
                                            String idempotencyKey, boolean bypassAdmission) {
        UserVideo video = requireOwnedVideo(userId, userVideoId);
        VideoAnalysisTask parseTask = taskMapper.selectByFileId(video.getFileId());
        if (parseTask == null) throw new BizException("解析任务不存在");

        boolean force = request != null && Boolean.TRUE.equals(request.getForce());
        AgentRequestKeyPolicy.NormalizedRequest normalized;
        try {
            normalized = AgentRequestKeyPolicy.normalize(request != null ? request.getGoal() : null,
                    request != null ? request.getArtifactTypes() : null, force);
        } catch (IllegalArgumentException e) {
            throw new BizException("artifactTypes 包含不支持的类型");
        }
        String normalizedIdempotencyKey = normalizeIdempotencyKey(idempotencyKey);
        String forceNonce = force
                ? (normalizedIdempotencyKey != null ? normalizedIdempotencyKey : UUID.randomUUID().toString())
                : null;
        String requestKey = AgentRequestKeyPolicy.requestKey(video.getFileId(), userId, normalized,
                properties.getPipelineVersion(), properties.getModelProfile(),
                forceNonce);

        AgentRun existing = runMapper.selectByRequestKey(requestKey);
        if (existing != null) {
            return toCreateVO(existing, parseTask.getId(), true);
        }

        if (bypassAdmission) {
            return persistRun(userId, userVideoId, video, parseTask, normalized, requestKey);
        }

        RLock requestLock = redissonClient.getLock("analysis:create:request:" + requestKey);
        boolean requestLocked = false;
        try {
            requestLocked = requestLock.tryLock(admissionProperties.getRequestLockWaitMs(), TimeUnit.MILLISECONDS);
            if (!requestLocked) {
                existing = awaitExistingRun(requestKey);
                if (existing != null) {
                    return toCreateVO(existing, parseTask.getId(), true);
                }
                throw new AdmissionException(409, "CREATE_IN_PROGRESS",
                        "相同分析请求正在创建，请稍后重试", 1);
            }
            existing = runMapper.selectByRequestKey(requestKey);
            if (existing != null) {
                return toCreateVO(existing, parseTask.getId(), true);
            }
            return createUnderUserLock(userId, userVideoId, video, parseTask, normalized, requestKey);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AdmissionException(503, "ADMISSION_INTERRUPTED", "分析请求被中断，请重试", 1);
        } catch (AdmissionException | BizException e) {
            throw e;
        } catch (RuntimeException e) {
            throw new AdmissionException(503, "ADMISSION_UNAVAILABLE", "分析准入服务暂不可用", 5);
        } finally {
            if (requestLocked && requestLock.isHeldByCurrentThread()) {
                requestLock.unlock();
            }
        }
    }

    private AnalysisCreateVO createUnderUserLock(Long userId, Long userVideoId, UserVideo video,
                                                  VideoAnalysisTask parseTask,
                                                  AgentRequestKeyPolicy.NormalizedRequest normalized,
                                                  String requestKey) throws InterruptedException {
        RLock userLock = redissonClient.getLock("analysis:create:user:" + userId);
        boolean userLocked = false;
        try {
            userLocked = userLock.tryLock(admissionProperties.getUserLockWaitMs(), TimeUnit.MILLISECONDS);
            if (!userLocked) {
                throw new AdmissionException(429, "USER_CREATE_BUSY",
                        "当前账户正在创建分析任务，请稍后重试", 1);
            }
            AgentRun existing = runMapper.selectByRequestKey(requestKey);
            if (existing != null) {
                return toCreateVO(existing, parseTask.getId(), true);
            }
            admissionService.check(userId);
            return persistRun(userId, userVideoId, video, parseTask, normalized, requestKey);
        } finally {
            if (userLocked && userLock.isHeldByCurrentThread()) {
                userLock.unlock();
            }
        }
    }

    private AnalysisCreateVO persistRun(Long userId, Long userVideoId, UserVideo video,
                                        VideoAnalysisTask parseTask,
                                        AgentRequestKeyPolicy.NormalizedRequest normalized,
                                        String requestKey) {

        AgentRun run = new AgentRun();
        run.setFileId(video.getFileId());
        run.setUserVideoId(userVideoId);
        run.setRequestUserId(userId);
        run.setGoal(normalized.goal());
        run.setGoalHash(HashUtils.sha256(normalized.goal()));
        run.setArtifactTypes(toJson(normalized.artifactTypes()));
        run.setRequestKey(requestKey);
        run.setVisibility(normalized.visibility());
        boolean contextReady = "SUCCESS".equals(parseTask.getStatus()) && parseTask.getContextVersion() != null;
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
            transactionTemplate.executeWithoutResult(status -> {
                runMapper.insert(run);
                if (contextReady) {
                    outboxService.enqueueAgent(run.getId(), run.getVersion(), "AGENT_CREATED",
                            "API_CREATE", VideoAnalysisQueueConfig.AGENT_ROUTING_KEY);
                } else {
                    outboxService.enqueueParse(parseTask.getId(), parseTask.getFileId(), parseTask.getVersion(),
                            "PARSE_REQUIRED_FOR_AGENT_" + run.getId(), "ANALYSIS_REQUEST",
                            VideoAnalysisQueueConfig.ROUTING_KEY);
                }
            });
        } catch (DuplicateKeyException e) {
            AgentRun existing = runMapper.selectByRequestKey(requestKey);
            if (existing != null) return toCreateVO(existing, parseTask.getId(), true);
            throw e;
        }
        return toCreateVO(run, parseTask.getId(), false);
    }

    public AnalysisCreateVO ensureDefaultRunForTask(Long taskId) {
        VideoAnalysisTask task = taskMapper.selectById(taskId);
        if (task == null) throw new BizException("解析任务不存在");
        UserVideo userVideo = userVideoMapper.selectById(task.getUserVideoId());
        if (userVideo == null) throw new BizException("用户视频不存在");
        return createAnalysis(userVideo.getUserId(), userVideo.getId(), new AnalysisCreateDTO(), null, true);
    }

    public void publishWaitingRuns(Long fileId) {
        for (AgentRun run : runMapper.selectWaitingByFileId(fileId)) {
            transactionTemplate.executeWithoutResult(status -> {
                if (runMapper.markContextReady(run.getId(), run.getVersion()) == 1) {
                    outboxService.enqueueAgent(run.getId(), run.getVersion() + 1,
                            "AGENT_CONTEXT_READY", "CONTEXT_READY",
                            VideoAnalysisQueueConfig.AGENT_ROUTING_KEY);
                }
            });
        }
    }

    public AnalysisRunVO getRun(Long userId, Long userVideoId, Long runId) {
        long started = System.nanoTime();
        try {
            AnalysisRunStatusRow row = runMapper.selectAuthorizedStatus(userId, userVideoId, runId);
            if (row == null) {
                requireRun(userId, userVideoId, runId);
                throw new BizException(404, "分析运行不存在");
            }
            return toRunVO(row);
        } finally {
            analysisMetrics.recordStatusLatency(System.nanoTime() - started);
        }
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
        transactionTemplate.executeWithoutResult(status -> {
            if (runMapper.resetForRetry(run.getId(), run.getVersion()) != 1) {
                throw new BizException(409, "分析运行状态已变化，请刷新后重试");
            }
            VideoAnalysisTask task = taskMapper.selectByFileId(run.getFileId());
            boolean contextReady = task != null && "SUCCESS".equals(task.getStatus())
                    && task.getContextVersion() != null;
            if (!contextReady) {
                if (task != null) {
                    outboxService.enqueueParse(task.getId(), task.getFileId(), task.getVersion(),
                            "PARSE_REQUIRED_FOR_AGENT_RETRY_" + runId, "ANALYSIS_RETRY",
                            VideoAnalysisQueueConfig.ROUTING_KEY);
                }
            } else {
                outboxService.enqueueAgent(runId, run.getVersion() + 1,
                        "AGENT_MANUAL_RETRY", "MANUAL_RETRY",
                        VideoAnalysisQueueConfig.AGENT_ROUTING_KEY);
            }
        });
    }

    private AgentRun requireRun(Long userId, Long userVideoId, Long runId) {
        UserVideo video = requireOwnedVideo(userId, userVideoId);
        AgentRun run = runMapper.selectById(runId);
        if (run == null || !video.getFileId().equals(run.getFileId())) {
            throw new BizException(404, "分析运行不存在");
        }
        if ("PRIVATE".equals(run.getVisibility()) && !userId.equals(run.getRequestUserId())) {
            throw new BizException(403, "无权访问该分析运行");
        }
        return run;
    }

    private UserVideo requireOwnedVideo(Long userId, Long userVideoId) {
        UserVideo video = userVideoMapper.selectOwnedById(userVideoId, userId);
        if (video != null) {
            return video;
        }
        if (userVideoMapper.selectOwnerId(userVideoId) == null) {
            throw new BizException(404, "视频不存在");
        }
        throw new BizException(403, "无权访问该视频");
    }

    private AnalysisCreateVO toCreateVO(AgentRun run, Long taskId, boolean reused) {
        return AnalysisCreateVO.builder().runId(run.getId()).status(run.getStatus())
                .parseTaskId(taskId).reused(reused).build();
    }

    private AnalysisRunVO toRunVO(AgentRun run, String currentContextVersion) {
        return AnalysisRunVO.builder().runId(run.getId()).fileId(run.getFileId()).status(run.getStatus())
                .currentPhase(run.getCurrentPhase()).progress(run.getProgress())
                .replanCount(run.getReplanCount()).maxReplans(run.getMaxReplans())
                .modelCallCount(run.getModelCallCount()).reusedCallCount(run.getReusedCallCount())
                .qualityStatus(run.getQualityStatus()).errorMsg(run.getErrorMsg())
                .contextVersion(currentContextVersion)
                .gmtCreate(run.getGmtCreate()).gmtModified(run.getGmtModified()).build();
    }

    private AnalysisRunVO toRunVO(AnalysisRunStatusRow row) {
        return AnalysisRunVO.builder().runId(row.getRunId()).fileId(row.getFileId()).status(row.getStatus())
                .currentPhase(row.getCurrentPhase()).progress(row.getProgress())
                .replanCount(row.getReplanCount()).maxReplans(row.getMaxReplans())
                .modelCallCount(row.getModelCallCount()).reusedCallCount(row.getReusedCallCount())
                .qualityStatus(row.getQualityStatus()).errorMsg(row.getErrorMsg())
                .contextVersion(row.getContextVersion()).parseStatus(row.getParseStatus())
                .parseCurrentStep(row.getParseCurrentStep()).parseProgress(row.getParseProgress())
                .parseRetryCount(row.getParseRetryCount())
                .gmtCreate(row.getGmtCreate()).gmtModified(row.getGmtModified()).build();
    }

    private String normalizeIdempotencyKey(String idempotencyKey) {
        if (idempotencyKey == null || idempotencyKey.isBlank()) {
            return null;
        }
        if (!IDEMPOTENCY_KEY_PATTERN.matcher(idempotencyKey).matches()) {
            throw new BizException("Idempotency-Key 必须为 8～128 位可打印 ASCII 字符");
        }
        return idempotencyKey;
    }

    private AgentRun awaitExistingRun(String requestKey) throws InterruptedException {
        long deadline = System.nanoTime()
                + TimeUnit.MILLISECONDS.toNanos(admissionProperties.getDuplicateWaitMs());
        do {
            AgentRun existing = runMapper.selectByRequestKey(requestKey);
            if (existing != null) {
                return existing;
            }
            Thread.sleep(25 + java.util.concurrent.ThreadLocalRandom.current().nextLong(26));
        } while (System.nanoTime() < deadline);
        return runMapper.selectByRequestKey(requestKey);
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
