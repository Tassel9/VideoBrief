package com.videobrief.service.impl;

import com.videobrief.common.exception.BizException;
import com.videobrief.model.dto.VideoUploadDTO;
import com.videobrief.service.OutboxService;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.MinioService;
import com.videobrief.service.config.UploadStorageProperties;
import com.videobrief.service.config.VideoMediaValidator;
import com.videobrief.service.mapper.FileObjectMapper;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.redisson.api.RLock;
import org.redisson.api.RedissonClient;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.transaction.support.TransactionTemplate;

import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.Mockito.*;

class VideoUploadIntegrityTest {
    @TempDir
    Path tempRoot;

    @Test
    void databaseFailureRemovesStagingAndUnreferencedFinalWithoutUsingFileNameAsCommand() throws Exception {
        byte[] body = new byte[64];
        String md5 = HexFormat.of().formatHex(MessageDigest.getInstance("MD5").digest(body));
        FileObjectMapper files = mock(FileObjectMapper.class);
        UserVideoMapper userVideos = mock(UserVideoMapper.class);
        VideoAnalysisTaskMapper tasks = mock(VideoAnalysisTaskMapper.class);
        MinioService minio = mock(MinioService.class);
        RedissonClient redisson = mock(RedissonClient.class);
        RLock lock = mock(RLock.class);
        TransactionTemplate transactions = mock(TransactionTemplate.class);
        OutboxService outbox = mock(OutboxService.class);
        VideoMediaValidator media = mock(VideoMediaValidator.class);
        UploadStorageProperties upload = new UploadStorageProperties();
        upload.setTempDir(tempRoot.toString());
        when(redisson.getLock("video:lock:" + md5)).thenReturn(lock);
        when(lock.tryLock(10, TimeUnit.SECONDS)).thenReturn(true);
        when(lock.isHeldByCurrentThread()).thenReturn(true);
        when(transactions.execute(any())).thenThrow(new DataIntegrityViolationException("forced"));

        VideoUploadServiceImpl service = new VideoUploadServiceImpl(files, userVideos, tasks,
                minio, redisson, transactions, new AnalysisProperties(), outbox, upload, media);
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5(md5);
        dto.setFileName("lesson;touch-owned.mp4");
        dto.setFileSize((long) body.length);
        dto.setContentType("video/mp4");

        assertThrows(BizException.class, () -> service.createOrReuseVideo(
                1L, dto, new ByteArrayInputStream(body)));

        String finalKey = "videos/" + md5.substring(0, 2) + "/" + md5 + ".mp4";
        verify(minio).copy(startsWith("staging/uploads/"), eq(finalKey));
        verify(minio).delete(finalKey);
        verify(minio).delete(startsWith("staging/uploads/"));
        try (var filesInTemp = Files.list(tempRoot)) {
            assertTrue(filesInTemp.findAny().isEmpty());
        }
        verify(lock).unlock();
    }
}
