package com.videobrief.service.impl;

import cn.hutool.core.util.StrUtil;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.core.metadata.IPage;
import com.baomidou.mybatisplus.extension.plugins.pagination.Page;
import com.videobrief.common.exception.BizException;
import com.videobrief.model.dto.VideoUploadDTO;
import com.videobrief.model.entity.FileObject;
import com.videobrief.model.entity.UserVideo;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.model.vo.UploadResultVO;
import com.videobrief.model.vo.VideoVO;
import com.videobrief.service.VideoUploadService;
import com.videobrief.service.config.MinioService;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.FileObjectMapper;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.redisson.api.RLock;
import org.redisson.api.RedissonClient;
import org.springframework.stereotype.Service;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.transaction.support.TransactionTemplate;

import java.io.InputStream;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;

/**
 * 视频上传服务实现
 */
@Service
@Slf4j
@RequiredArgsConstructor
public class VideoUploadServiceImpl implements VideoUploadService {

    private final FileObjectMapper fileObjectMapper;
    private final UserVideoMapper userVideoMapper;
    private final VideoAnalysisTaskMapper taskMapper;
    private final MinioService minioService;
    private final RedissonClient redissonClient;
    private final TransactionTemplate transactionTemplate;
    private final ObjectProvider<RabbitTemplate> rabbitTemplateProvider;
    private final AnalysisProperties analysisProperties;

    private static final Set<String>
            ALLOWED_EXTENSIONS = Set.of("mp4", "mov", "avi", "mkv", "flv", "wmv", "webm");
    private static final Set<String> ALLOWED_CONTENT_TYPES = Set.of(
            "video/mp4", "video/quicktime", "video/x-msvideo", "video/x-matroska",
            "video/x-flv", "video/x-ms-wmv", "video/webm",
            "application/octet-stream" // 允许未知类型通过
    );
    private static final long MAX_FILE_SIZE = 2L * 1024 * 1024 * 1024; // 2GB

    @Override
    public UploadResultVO createOrReuseVideo(Long userId, VideoUploadDTO dto, InputStream inputStream) {
        validateUploadParams(dto);
        String fileMd5 = dto.getFileMd5().toLowerCase();
        UploadResultVO reusable = reuseExistingVideo(userId, dto);
        if (reusable != null) {
            return reusable;
        }

        // 外部存储调用明确位于数据库事务外。
        String objectKey = buildObjectKey(fileMd5, dto.getFileName());
        minioService.upload(objectKey, inputStream, dto.getFileSize(), dto.getContentType());

        RLock lock = acquireFileLock(fileMd5);
        try {
            Registration registration = transactionTemplate.execute(status -> {
                FileObject fileObject = fileObjectMapper.selectByMd5(fileMd5);
                boolean isNewFile = (fileObject == null);
                if (isNewFile) {
                    fileObject = new FileObject();
                    fileObject.setFileMd5(fileMd5);
                    fileObject.setFileName(dto.getFileName());
                    fileObject.setFileSize(dto.getFileSize());
                    fileObject.setContentType(dto.getContentType());
                    fileObject.setObjectKey(objectKey);
                    fileObject.setBucket("videobrief");
                    fileObject.setGmtCreate(LocalDateTime.now());
                    fileObject.setGmtModified(LocalDateTime.now());
                    fileObjectMapper.insert(fileObject);
                } else {
                    log.info("File already exists in MinIO, reusing existing object: md5={}", fileMd5);
                }
                UserVideo existVideo = userVideoMapper.selectByUserIdAndFileId(userId, fileObject.getId());
                boolean isNewUserVideo = (existVideo == null);
                if (isNewUserVideo) {
                    UserVideo userVideo = new UserVideo();
                    userVideo.setUserId(userId);
                    userVideo.setFileId(fileObject.getId());
                    userVideo.setVideoTitle(StrUtil.blankToDefault(dto.getVideoTitle(), dto.getFileName()));
                    userVideo.setGmtCreate(LocalDateTime.now());
                    userVideo.setGmtModified(LocalDateTime.now());
                    userVideoMapper.insert(userVideo);
                    existVideo = userVideo;
                }
                VideoAnalysisTask task;
                if (isNewFile) {
                    task = new VideoAnalysisTask();
                    task.setFileId(fileObject.getId());
                    task.setUserVideoId(existVideo.getId());
                    task.setStatus("WAITING");
                    task.setProgress(0);
                    task.setRetryCount(0);
                    task.setPipelineVersion(analysisProperties.getPipelineVersion());
                    task.setQualityStatus("PENDING");
                    task.setVersion(0);
                    task.setGmtCreate(LocalDateTime.now());
                    task.setGmtModified(LocalDateTime.now());
                    taskMapper.insert(task);
                } else {
                    task = taskMapper.selectByFileId(fileObject.getId());
                }
                UploadResultVO result = UploadResultVO.builder()
                        .userVideoId(existVideo.getId())
                        .fileId(fileObject.getId())
                        .taskId(task != null ? task.getId() : null)
                        .fileMd5(fileMd5)
                        .fileName(dto.getFileName())
                        .fileSize(dto.getFileSize())
                        .status(task != null ? task.getStatus() : "WAITING")
                        .reused(!isNewFile || !isNewUserVideo)
                        .build();
                return new Registration(result, isNewFile, task != null ? task.getId() : null);
            });
            if (registration == null) {
                throw new BizException("视频记录创建失败");
            }
            if (registration.newFile() && registration.taskId() != null
                    && !Boolean.FALSE.equals(dto.getAutoAnalyze())) {
                sendTaskToMq(registration.taskId());
            }
            return registration.result();
        } finally {
            unlock(lock);
        }
    }

    @Override
    public UploadResultVO reuseExistingVideo(Long userId, VideoUploadDTO dto) {
        validateUploadParams(dto);
        String fileMd5 = dto.getFileMd5().toLowerCase();
        if (fileObjectMapper.selectByMd5(fileMd5) == null) {
            return null;
        }
        RLock lock = acquireFileLock(fileMd5);
        try {
            return transactionTemplate.execute(status -> {
                FileObject fileObject = fileObjectMapper.selectByMd5(fileMd5);
                if (fileObject == null) return null;
                UserVideo userVideo = userVideoMapper.selectByUserIdAndFileId(userId, fileObject.getId());
                if (userVideo == null) {
                    userVideo = new UserVideo();
                    userVideo.setUserId(userId);
                    userVideo.setFileId(fileObject.getId());
                    userVideo.setVideoTitle(StrUtil.blankToDefault(dto.getVideoTitle(), dto.getFileName()));
                    userVideo.setGmtCreate(LocalDateTime.now());
                    userVideo.setGmtModified(LocalDateTime.now());
                    userVideoMapper.insert(userVideo);
                }
                VideoAnalysisTask task = taskMapper.selectByFileId(fileObject.getId());
                return UploadResultVO.builder()
                        .userVideoId(userVideo.getId())
                        .fileId(fileObject.getId())
                        .taskId(task != null ? task.getId() : null)
                        .fileMd5(fileObject.getFileMd5())
                        .fileName(fileObject.getFileName())
                        .fileSize(fileObject.getFileSize())
                        .status(task != null ? task.getStatus() : "WAITING")
                        .reused(true)
                        .build();
            });
        } finally {
            unlock(lock);
        }
    }

    @Override
    public List<VideoVO> listVideos(Long userId, int page, int size, String keyword) {
        Page<UserVideo> pageParam = new Page<>(page, size);
        IPage<UserVideo> userVideoPage = userVideoMapper.selectPageByUserId(pageParam, userId, keyword);

        if (userVideoPage.getRecords().isEmpty()) {
            return Collections.emptyList();
        }

        // 批量查询关联的 file_object 和 task
        List<Long> fileIds = userVideoPage.getRecords().stream()
                .map(UserVideo::getFileId).collect(Collectors.toList());

        List<FileObject> files = fileObjectMapper.selectBatchIds(fileIds);
        var fileMap = files.stream().collect(Collectors.toMap(FileObject::getId, f -> f));

        List<VideoAnalysisTask> tasks = new ArrayList<>();
        for (Long fileId : fileIds) {
            VideoAnalysisTask task = taskMapper.selectByFileId(fileId);
            if (task != null) tasks.add(task);
        }
        var taskMap = tasks.stream().collect(Collectors.toMap(VideoAnalysisTask::getFileId, t -> t));

        return userVideoPage.getRecords().stream()
                .map(uv -> {
                    FileObject fo = fileMap.get(uv.getFileId());
                    VideoAnalysisTask t = taskMap.get(uv.getFileId());
                    return VideoVO.builder()
                            .id(uv.getId())
                            .fileName(fo != null ? fo.getFileName() : "")
                            .videoTitle(uv.getVideoTitle())
                            .fileSize(fo != null ? fo.getFileSize() : 0L)
                            .fileMd5(fo != null ? fo.getFileMd5() : "")
                            .contentType(fo != null ? fo.getContentType() : "")
                            .status(t != null ? t.getStatus() : "WAITING")
                            .currentStep(t != null ? t.getCurrentStep() : null)
                            .progress(t != null ? t.getProgress() : 0)
                            .retryCount(t != null ? t.getRetryCount() : 0)
                            .errorMsg(t != null ? t.getErrorMsg() : null)
                            .gmtCreate(uv.getGmtCreate())
                            .build();
                })
                .collect(Collectors.toList());
    }

    @Override
    public VideoVO getVideoDetail(Long userId, Long userVideoId) {
        UserVideo userVideo = userVideoMapper.selectById(userVideoId);
        if (userVideo == null) {
            throw new BizException("视频不存在");
        }
        // 权限校验
        if (!userVideo.getUserId().equals(userId)) {
            throw new BizException(403, "无权访问该视频");
        }

        FileObject fileObject = fileObjectMapper.selectById(userVideo.getFileId());
        VideoAnalysisTask task = taskMapper.selectByFileId(userVideo.getFileId());

        return VideoVO.builder()
                .id(userVideo.getId())
                .fileName(fileObject != null ? fileObject.getFileName() : "")
                .videoTitle(userVideo.getVideoTitle())
                .fileSize(fileObject != null ? fileObject.getFileSize() : 0L)
                .fileMd5(fileObject != null ? fileObject.getFileMd5() : "")
                .contentType(fileObject != null ? fileObject.getContentType() : "")
                .status(task != null ? task.getStatus() : "WAITING")
                .currentStep(task != null ? task.getCurrentStep() : null)
                .progress(task != null ? task.getProgress() : 0)
                .retryCount(task != null ? task.getRetryCount() : 0)
                .errorMsg(task != null ? task.getErrorMsg() : null)
                .gmtCreate(userVideo.getGmtCreate())
                .build();
    }

    // ---- 私有方法 ----

    private void validateUploadParams(VideoUploadDTO dto) {
        if (dto == null || StrUtil.isBlank(dto.getFileMd5())
                || !dto.getFileMd5().matches("^[a-fA-F0-9]{32}$")) {
            throw new BizException("MD5 格式不正确");
        }
        if (StrUtil.isBlank(dto.getFileName())) {
            throw new BizException("文件名不能为空");
        }
        // 校验文件后缀
        String ext = getFileExtension(dto.getFileName());
        if (ext != null && !ALLOWED_EXTENSIONS.contains(ext.toLowerCase())) {
            throw new BizException("不支持的文件类型: " + ext + "，仅支持 mp4/mov/avi/mkv/flv/wmv/webm");
        }

        // 校验 content-type
        if (StrUtil.isNotBlank(dto.getContentType())
                && !ALLOWED_CONTENT_TYPES.contains(dto.getContentType().toLowerCase())) {
            throw new BizException("不支持的文件格式: " + dto.getContentType());
        }

        // 校验文件大小
        if (dto.getFileSize() == null || dto.getFileSize() <= 0) {
            throw new BizException("文件大小必须为正数");
        }
        if (dto.getFileSize() > MAX_FILE_SIZE) {
            throw new BizException("文件大小超过限制（最大 2GB）");
        }
    }

    private String buildObjectKey(String fileMd5, String fileName) {
        String ext = getFileExtension(fileName);
        String suffix = ext != null ? "." + ext : "";
        return "videos/" + fileMd5.substring(0, 2) + "/" + fileMd5 + suffix;
    }

    private String getFileExtension(String fileName) {
        if (StrUtil.isBlank(fileName) || !fileName.contains(".")) {
            return null;
        }
        return fileName.substring(fileName.lastIndexOf('.') + 1);
    }

    private void sendTaskToMq(Long taskId) {
        try {
            RabbitTemplate rabbitTemplate = rabbitTemplateProvider.getIfAvailable();
            if (rabbitTemplate == null) {
                log.warn("RabbitTemplate unavailable; task remains WAITING: taskId={}", taskId);
                return;
            }
            VideoAnalysisTask task = taskMapper.selectById(taskId);
            rabbitTemplate.convertAndSend(
                    VideoAnalysisQueueConfig.EXCHANGE,
                    VideoAnalysisQueueConfig.ROUTING_KEY,
                    VideoParseRequestedV2.of(taskId, task != null ? task.getFileId() : null, "UPLOAD_COMMITTED"));
            log.info("Analysis task published after database commit: taskId={}", taskId);
        } catch (Exception e) {
            log.error("Failed to send task to MQ: taskId={}", taskId, e);
        }
    }

    private RLock acquireFileLock(String fileMd5) {
        RLock lock = redissonClient.getLock("video:lock:" + fileMd5);
        try {
            if (!lock.tryLock(10, 30, TimeUnit.SECONDS)) {
                throw new BizException("系统繁忙，请稍后重试");
            }
            return lock;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new BizException("系统繁忙，请稍后重试");
        }
    }

    private void unlock(RLock lock) {
        if (lock != null && lock.isHeldByCurrentThread()) {
            lock.unlock();
        }
    }

    private record Registration(UploadResultVO result, boolean newFile, Long taskId) {}
}
