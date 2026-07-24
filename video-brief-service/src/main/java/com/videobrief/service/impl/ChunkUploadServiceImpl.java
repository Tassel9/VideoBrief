package com.videobrief.service.impl;

import cn.hutool.core.io.FileUtil;
import cn.hutool.core.util.StrUtil;
import com.videobrief.common.exception.AdmissionException;
import com.videobrief.common.exception.BizException;
import com.videobrief.model.dto.ChunkInitDTO;
import com.videobrief.model.entity.UploadSession;
import com.videobrief.model.vo.ChunkInitVO;
import com.videobrief.model.vo.ChunkProgressVO;
import com.videobrief.model.vo.UploadResultVO;
import com.videobrief.service.ChunkUploadService;
import com.videobrief.service.VideoUploadService;
import com.videobrief.service.config.UploadCapacityCoordinator;
import com.videobrief.service.config.UploadStorageProperties;
import com.videobrief.service.mapper.UploadSessionMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.redisson.api.RLock;
import org.redisson.api.RedissonClient;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.io.*;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;

/**
 * 分片上传服务实现
 */
@Service
@Slf4j
@RequiredArgsConstructor
public class ChunkUploadServiceImpl implements ChunkUploadService {

    private final UploadSessionMapper sessionMapper;
    private final UploadStorageProperties uploadProps;
    private final StringRedisTemplate stringRedisTemplate;
    private final RedissonClient redissonClient;
    private final VideoUploadService videoUploadService;
    private final UploadCapacityCoordinator capacityCoordinator;

    private static final String REDIS_CHUNK_PREFIX = "upload:chunk:";
    private static final String REDIS_INFO_PREFIX = "upload:info:";
    private static final String REDIS_LOCK_PREFIX = "upload:lock:";

    @Override
    @Transactional
    public ChunkInitVO initUpload(Long userId, ChunkInitDTO dto) {
        validateInitParams(dto);
        String fileMd5 = dto.getFileMd5().toLowerCase();
        int totalChunks = (int) Math.ceil((double) dto.getFileSize() / dto.getChunkSize());

        var uploadDto = new com.videobrief.model.dto.VideoUploadDTO();
        uploadDto.setFileMd5(fileMd5);
        uploadDto.setFileName(dto.getFileName());
        uploadDto.setFileSize(dto.getFileSize());
        uploadDto.setContentType(dto.getContentType());
        uploadDto.setVideoTitle(dto.getVideoTitle());
        uploadDto.setAutoAnalyze(dto.getAutoAnalyze());
        UploadResultVO instant = videoUploadService.reuseExistingVideo(userId, uploadDto);
        if (instant != null) {
            return ChunkInitVO.builder()
                    .fileMd5(fileMd5)
                    .fileName(dto.getFileName())
                    .fileSize(dto.getFileSize())
                    .chunkSize(dto.getChunkSize())
                    .totalChunks(0)
                    .uploadedChunks(Collections.emptySet())
                    .status(instant.getStatus())
                    .instantUpload(true)
                    .resumed(false)
                    .userVideoId(instant.getUserVideoId())
                    .build();
        }

        UploadSession resumable = sessionMapper.selectResumable(userId, fileMd5, dto.getFileSize());
        if (resumable != null && resumable.getChunkSize().equals(dto.getChunkSize())) {
            if ("FAILED".equals(resumable.getStatus())) {
                sessionMapper.updateStatus(resumable.getUploadId(), "UPLOADING", null);
                resumable.setStatus("UPLOADING");
            }
            cacheSession(resumable);
            Set<Integer> uploadedChunks = getUploadedChunks(resumable.getUploadId());
            return ChunkInitVO.builder()
                    .uploadId(resumable.getUploadId())
                    .fileMd5(fileMd5)
                    .fileName(resumable.getFileName())
                    .fileSize(resumable.getFileSize())
                    .chunkSize(resumable.getChunkSize())
                    .totalChunks(resumable.getTotalChunks())
                    .uploadedChunks(uploadedChunks)
                    .status(resumable.getStatus())
                    .instantUpload(false)
                    .resumed(true)
                    .build();
        }

        String uploadId = UUID.randomUUID().toString().replace("-", "");

        // 写入 MySQL
        UploadSession session = new UploadSession();
        session.setUploadId(uploadId);
        session.setUserId(userId);
        session.setFileMd5(fileMd5);
        session.setFileName(dto.getFileName());
        session.setFileSize(dto.getFileSize());
        session.setChunkSize(dto.getChunkSize());
        session.setTotalChunks(totalChunks);
        session.setAutoAnalyze(!Boolean.FALSE.equals(dto.getAutoAnalyze()));
        session.setStatus("UPLOADING");
        session.setGmtCreate(LocalDateTime.now());
        session.setGmtModified(LocalDateTime.now());
        sessionMapper.insert(session);

        cacheSession(session);

        // 确保临时目录存在
        Path chunkDir = getChunkDir(uploadId);
        try {
            Files.createDirectories(chunkDir);
        } catch (IOException e) {
            throw new BizException("创建上传目录失败");
        }

        // 检查已存在的分片（断点续传）
        Set<Integer> uploadedChunks = scanExistingChunks(chunkDir);

        return ChunkInitVO.builder()
                .uploadId(uploadId)
                .fileMd5(fileMd5)
                .fileName(dto.getFileName())
                .fileSize(dto.getFileSize())
                .chunkSize(dto.getChunkSize())
                .totalChunks(totalChunks)
                .uploadedChunks(uploadedChunks)
                .status("UPLOADING")
                .instantUpload(false)
                .resumed(false)
                .build();
    }

    @Override
    public void uploadChunk(Long userId, String uploadId, int chunkIndex, String chunkMd5,
                            InputStream inputStream, long chunkSize) {
        // 校验归属
        UploadSession session = getAndValidateSession(uploadId, userId);
        if (chunkIndex < 0 || chunkIndex >= session.getTotalChunks()) {
            throw new BizException("分片序号超出范围: " + chunkIndex);
        }
        if (StrUtil.isBlank(chunkMd5) || !chunkMd5.matches("^[a-fA-F0-9]{32}$")) {
            throw new BizException("分片 MD5 格式不正确");
        }
        long expectedSize = chunkIndex == session.getTotalChunks() - 1
                ? session.getFileSize() - session.getChunkSize() * (session.getTotalChunks() - 1L)
                : session.getChunkSize();
        if (chunkSize != expectedSize) {
            throw new BizException("分片大小不正确: expected=" + expectedSize + ", actual=" + chunkSize);
        }

        // 写入本地临时文件
        Path chunkDir = getChunkDir(uploadId);
        Path chunkFile = chunkDir.resolve(String.valueOf(chunkIndex));
        if (Files.exists(chunkFile)) {
            try {
                if (computeFileMd5(chunkFile).equalsIgnoreCase(chunkMd5)) {
                    markChunkUploaded(uploadId, chunkIndex);
                    return;
                }
            } catch (Exception e) {
                throw new BizException("读取已有分片失败");
            }
            throw new BizException("同一分片序号已存在不同内容");
        }
        Path partFile = chunkDir.resolve(chunkIndex + "." + UUID.randomUUID() + ".part");
        try {
            Files.createDirectories(chunkDir);
            try (OutputStream os = Files.newOutputStream(partFile)) {
                inputStream.transferTo(os);
            }
            String actualMd5 = computeFileMd5(partFile);
            if (!actualMd5.equalsIgnoreCase(chunkMd5)) {
                Files.deleteIfExists(partFile);
                throw new BizException("分片 MD5 校验失败");
            }
            try {
                Files.move(partFile, chunkFile, StandardCopyOption.ATOMIC_MOVE);
            } catch (java.nio.file.AtomicMoveNotSupportedException e) {
                Files.move(partFile, chunkFile);
            }
        } catch (BizException e) {
            throw e;
        } catch (IOException e) {
            try { Files.deleteIfExists(partFile); } catch (IOException ignored) {}
            log.error("Chunk write failed: uploadId={}, index={}", uploadId, chunkIndex, e);
            throw new BizException("分片写入失败");
        } catch (Exception e) {
            try { Files.deleteIfExists(partFile); } catch (IOException ignored) {}
            throw new BizException("分片校验失败");
        }

        markChunkUploaded(uploadId, chunkIndex);

        log.debug("Chunk uploaded: uploadId={}, index={}, size={}", uploadId, chunkIndex, chunkSize);
    }

    @Override
    public ChunkProgressVO getProgress(Long userId, String uploadId) {
        UploadSession session = getAndValidateSession(uploadId, userId);

        Set<Integer> uploaded = getUploadedChunks(uploadId);

        return ChunkProgressVO.builder()
                .uploadId(uploadId)
                .fileName(session.getFileName())
                .fileSize(session.getFileSize())
                .chunkSize(session.getChunkSize())
                .totalChunks(session.getTotalChunks())
                .uploadedCount(uploaded.size())
                .uploadedChunks(uploaded)
                .progressPercent(session.getTotalChunks() > 0
                        ? Math.round(uploaded.size() * 10000.0 / session.getTotalChunks()) / 100.0
                        : 0)
                .build();
    }

    @Override
    public UploadResultVO completeUpload(Long userId, String uploadId) {
        String lockKey = REDIS_LOCK_PREFIX + uploadId;
        RLock lock = redissonClient.getLock(lockKey);
        boolean locked;
        try {
            locked = lock.tryLock(10, 30, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new BizException("系统繁忙，请稍后重试");
        }
        if (!locked) {
            throw new BizException("合并进行中，请勿重复操作");
        }

        try {
            UploadSession session = getAndValidateSession(uploadId, userId);

            if ("COMPLETED".equals(session.getStatus())) {
                var dto = toVideoUploadDto(session);
                UploadResultVO existing = videoUploadService.reuseExistingVideo(userId, dto);
                if (existing != null) return existing;
                throw new BizException("该上传会话已完成但视频记录不存在");
            }

            UploadCapacityCoordinator.Reservation reservation =
                    capacityCoordinator.acquire(session.getFileSize(), session.getFileSize());
            if (!reservation.acquired()) {
                rejectCapacity(reservation.outcome());
            }
            try (reservation) {
            if (sessionMapper.markMerging(uploadId) == 0) {
                throw new BizException("上传会话状态已变化，请刷新后重试");
            }

            // 校验所有分片存在
            Path chunkDir = getChunkDir(uploadId);
            for (int i = 0; i < session.getTotalChunks(); i++) {
                Path chunkFile = chunkDir.resolve(String.valueOf(i));
                if (!Files.exists(chunkFile)) {
                    sessionMapper.updateStatus(uploadId, "FAILED", "缺失分片: " + i);
                    throw new BizException("缺失分片: " + i + "，请重新上传");
                }
                // 校验分片大小（非最后一片）
                if (i < session.getTotalChunks() - 1) {
                    try {
                        long actualSize = Files.size(chunkFile);
                        long expectedSize = session.getChunkSize();
                        if (actualSize != expectedSize) {
                            sessionMapper.updateStatus(uploadId, "FAILED",
                                    "分片 " + i + " 大小异常");
                            throw new BizException("分片 " + i + " 大小异常");
                        }
                    } catch (IOException e) {
                        sessionMapper.updateStatus(uploadId, "FAILED", "无法读取分片 " + i);
                        throw new BizException("无法读取分片 " + i);
                    }
                }
            }

            // 合并分片
            Path mergedFile = Paths.get(uploadProps.getTempDir(), "merge", uploadId + ".mp4");
            boolean mergeCompleted = false;
            try {
                Files.createDirectories(mergedFile.getParent());
                try (OutputStream os = Files.newOutputStream(mergedFile)) {
                    for (int i = 0; i < session.getTotalChunks(); i++) {
                        Path chunkFile = chunkDir.resolve(String.valueOf(i));
                        Files.copy(chunkFile, os);
                    }
                }

                // 计算合并后文件的 MD5
                String actualMd5 = computeFileMd5(mergedFile);
                if (!actualMd5.equalsIgnoreCase(session.getFileMd5())) {
                    sessionMapper.updateStatus(uploadId, "FAILED", "文件 MD5 校验失败");
                    try { Files.deleteIfExists(mergedFile); } catch (IOException ignored) {}
                    throw new BizException("文件 MD5 校验失败，请重新上传");
                }

                // 上传到 MinIO 并创建视频记录（复用 M1 逻辑）
                var dto = toVideoUploadDto(session);

                try (InputStream fis = Files.newInputStream(mergedFile)) {
                    UploadResultVO result = videoUploadService.createOrReuseVideo(userId, dto, fis);
                    // 标记完成
                    sessionMapper.updateStatus(uploadId, "COMPLETED", null);
                    mergeCompleted = true;
                    return result;
                }

            } catch (BizException e) {
                throw e;
            } catch (Exception e) {
                log.error("Merge failed: uploadId={}", uploadId, e);
                sessionMapper.updateStatus(uploadId, "FAILED", "合并失败: " + e.getMessage());
                throw new BizException("文件合并失败");
            } finally {
                // 清理临时文件
                try { FileUtil.del(mergedFile); } catch (Exception ignored) {}
                if (mergeCompleted) {
                    cleanupTempDir(uploadId);
                }
            }
            }
        } finally {
            if (lock.isHeldByCurrentThread()) {
                lock.unlock();
            }
        }
    }

    private void rejectCapacity(UploadCapacityCoordinator.Outcome outcome) {
        switch (outcome) {
            case TOO_MANY -> throw new AdmissionException(429, "UPLOAD_CONCURRENCY_LIMIT",
                    "当前上传任务过多，请稍后重试", 5);
            case INSUFFICIENT_CAPACITY -> throw new BizException(507, "上传临时空间配额不足");
            case INSUFFICIENT_DISK -> throw new BizException(507, "上传临时空间不足");
            default -> throw new AdmissionException(503, "UPLOAD_COORDINATOR_UNAVAILABLE",
                    "上传容量协调服务不可用", 5);
        }
    }

    // ---- 私有方法 ----

    private void validateInitParams(ChunkInitDTO dto) {
        if (dto.getFileSize() > uploadProps.getMaxFileSize()) {
            throw new BizException("文件大小超过限制（最大 2GB）");
        }
        if (dto.getChunkSize() < 1024 * 1024 || dto.getChunkSize() > 20 * 1024 * 1024) {
            throw new BizException("分片大小需在 1MB-20MB 之间");
        }
        String ext = FileUtil.extName(dto.getFileName());
        Set<String> allowed = Set.of("mp4", "mov", "avi", "mkv", "flv", "wmv", "webm");
        if (ext == null || !allowed.contains(ext.toLowerCase())) {
            throw new BizException("不支持的文件类型: " + ext);
        }
    }

    private UploadSession getAndValidateSession(String uploadId, Long userId) {
        UploadSession session = sessionMapper.selectByUploadId(uploadId);
        if (session == null) {
            throw new BizException("上传会话不存在");
        }
        if (!session.getUserId().equals(userId)) {
            throw new BizException(403, "无权访问该上传会话");
        }
        return session;
    }

    private Path getChunkDir(String uploadId) {
        return Paths.get(uploadProps.getTempDir(), uploadId);
    }

    private Set<Integer> scanExistingChunks(Path chunkDir) {
        if (!Files.exists(chunkDir)) return Collections.emptySet();
        File[] files = chunkDir.toFile().listFiles();
        if (files == null) return Collections.emptySet();
        return Arrays.stream(files)
                .filter(File::isFile)
                .map(f -> {
                    try { return Integer.parseInt(f.getName()); }
                    catch (NumberFormatException e) { return null; }
                })
                .filter(Objects::nonNull)
                .collect(Collectors.toSet());
    }

    Set<Integer> getUploadedChunks(String uploadId) {
        // 优先从 Redis 读取
        Set<String> members = stringRedisTemplate.opsForSet().members(REDIS_CHUNK_PREFIX + uploadId);
        if (members != null && !members.isEmpty()) {
            return members.stream().map(Integer::parseInt).collect(Collectors.toSet());
        }
        // 降级从本地目录读取
        return scanExistingChunks(getChunkDir(uploadId));
    }

    private String computeFileMd5(Path filePath) throws Exception {
        MessageDigest md = MessageDigest.getInstance("MD5");
        try (InputStream is = Files.newInputStream(filePath);
             DigestInputStream dis = new DigestInputStream(is, md)) {
            byte[] buf = new byte[8192];
            while (dis.read(buf) != -1) { /* read all */ }
        }
        byte[] digest = md.digest();
        StringBuilder sb = new StringBuilder();
        for (byte b : digest) {
            sb.append(String.format("%02x", b));
        }
        return sb.toString();
    }

    private void cleanupTempDir(String uploadId) {
        try {
            stringRedisTemplate.delete(REDIS_CHUNK_PREFIX + uploadId);
            stringRedisTemplate.delete(REDIS_INFO_PREFIX + uploadId);
            Path chunkDir = getChunkDir(uploadId);
            FileUtil.del(chunkDir.toFile());
        } catch (Exception e) {
            log.warn("Cleanup temp dir failed: uploadId={}", uploadId, e);
        }
    }

    private void cacheSession(UploadSession session) {
        Map<String, String> infoMap = new HashMap<>();
        infoMap.put("userId", session.getUserId().toString());
        infoMap.put("fileMd5", session.getFileMd5());
        infoMap.put("fileName", session.getFileName());
        infoMap.put("fileSize", session.getFileSize().toString());
        infoMap.put("chunkSize", session.getChunkSize().toString());
        infoMap.put("totalChunks", String.valueOf(session.getTotalChunks()));
        infoMap.put("autoAnalyze", String.valueOf(!Boolean.FALSE.equals(session.getAutoAnalyze())));
        stringRedisTemplate.opsForHash().putAll(REDIS_INFO_PREFIX + session.getUploadId(), infoMap);
        stringRedisTemplate.expire(REDIS_INFO_PREFIX + session.getUploadId(), 25, TimeUnit.HOURS);
    }

    private void markChunkUploaded(String uploadId, int chunkIndex) {
        stringRedisTemplate.opsForSet().add(REDIS_CHUNK_PREFIX + uploadId, String.valueOf(chunkIndex));
        stringRedisTemplate.expire(REDIS_CHUNK_PREFIX + uploadId, 25, TimeUnit.HOURS);
    }

    private com.videobrief.model.dto.VideoUploadDTO toVideoUploadDto(UploadSession session) {
        var dto = new com.videobrief.model.dto.VideoUploadDTO();
        dto.setFileMd5(session.getFileMd5());
        dto.setFileName(session.getFileName());
        dto.setFileSize(session.getFileSize());
        dto.setContentType("video/mp4");
        dto.setAutoAnalyze(!Boolean.FALSE.equals(session.getAutoAnalyze()));
        return dto;
    }
}
