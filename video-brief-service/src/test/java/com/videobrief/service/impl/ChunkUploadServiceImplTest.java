package com.videobrief.service.impl;

import com.videobrief.common.exception.BizException;
import com.videobrief.model.entity.UploadSession;
import com.videobrief.service.VideoUploadService;
import com.videobrief.service.config.UploadStorageProperties;
import com.videobrief.service.mapper.UploadSessionMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.redisson.api.RedissonClient;
import org.springframework.data.redis.core.SetOperations;
import org.springframework.data.redis.core.StringRedisTemplate;

import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class ChunkUploadServiceImplTest {

    @TempDir
    Path tempDir;

    private UploadSessionMapper sessionMapper;
    private SetOperations<String, String> setOperations;
    private ChunkUploadServiceImpl service;

    @BeforeEach
    @SuppressWarnings("unchecked")
    void setUp() {
        sessionMapper = mock(UploadSessionMapper.class);
        StringRedisTemplate redisTemplate = mock(StringRedisTemplate.class);
        setOperations = mock(SetOperations.class);
        when(redisTemplate.opsForSet()).thenReturn(setOperations);
        when(redisTemplate.expire(any(String.class), anyLong(), any())).thenReturn(true);

        UploadStorageProperties properties = new UploadStorageProperties();
        properties.setTempDir(tempDir.toString());
        service = new ChunkUploadServiceImpl(
                sessionMapper,
                properties,
                redisTemplate,
                mock(RedissonClient.class),
                mock(VideoUploadService.class));
    }

    @Test
    void uploadsAtomicallyAndAcceptsSameChunkAgain() throws Exception {
        byte[] content = "video-chunk".getBytes();
        UploadSession session = session(content.length);
        when(sessionMapper.selectByUploadId("upload-1")).thenReturn(session);
        String md5 = md5(content);

        service.uploadChunk(7L, "upload-1", 0, md5,
                new ByteArrayInputStream(content), content.length);
        service.uploadChunk(7L, "upload-1", 0, md5,
                new ByteArrayInputStream(content), content.length);

        assertArrayEquals(content, Files.readAllBytes(tempDir.resolve("upload-1/0")));
        assertFalse(Files.list(tempDir.resolve("upload-1"))
                .anyMatch(path -> path.getFileName().toString().endsWith(".part")));
        verify(setOperations, org.mockito.Mockito.times(2)).add("upload:chunk:upload-1", "0");
    }

    @Test
    void rejectsChunkWhenContentDoesNotMatchMd5() throws Exception {
        byte[] content = "video-chunk".getBytes();
        when(sessionMapper.selectByUploadId("upload-2")).thenReturn(session(content.length));

        assertThrows(BizException.class, () -> service.uploadChunk(
                7L, "upload-2", 0, "00000000000000000000000000000000",
                new ByteArrayInputStream(content), content.length));

        assertFalse(Files.exists(tempDir.resolve("upload-2/0")));
        if (Files.exists(tempDir.resolve("upload-2"))) {
            assertFalse(Files.list(tempDir.resolve("upload-2"))
                    .anyMatch(path -> path.getFileName().toString().endsWith(".part")));
        }
    }

    private UploadSession session(long fileSize) {
        UploadSession session = new UploadSession();
        session.setUploadId("upload");
        session.setUserId(7L);
        session.setFileSize(fileSize);
        session.setChunkSize(5L * 1024 * 1024);
        session.setTotalChunks(1);
        session.setStatus("UPLOADING");
        return session;
    }

    private String md5(byte[] content) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("MD5").digest(content));
    }
}
