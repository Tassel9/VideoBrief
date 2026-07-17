package com.videobrief.service.config;

import com.videobrief.model.entity.UploadSession;
import com.videobrief.service.mapper.UploadSessionMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.data.redis.core.StringRedisTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class UploadCleanupJobTest {
    @TempDir
    Path tempRoot;

    @Test
    void cleansExpiredMergingSessionFilesRedisAndMarksDone() throws Exception {
        UploadSessionMapper mapper = mock(UploadSessionMapper.class);
        StringRedisTemplate redis = mock(StringRedisTemplate.class);
        UploadStorageProperties properties = new UploadStorageProperties();
        properties.setTempDir(tempRoot.toString());
        properties.setCleanupHours(3);
        properties.setCleanupLeaseSeconds(30);

        UploadSession session = new UploadSession();
        session.setId(8L);
        session.setUploadId("upload-safe-8");
        session.setStatus("MERGING");
        session.setVersion(4);
        session.setCleanupAttemptCount(0);
        Path chunkDirectory = Files.createDirectories(tempRoot.resolve(session.getUploadId()));
        Files.writeString(chunkDirectory.resolve("0.chunk"), "chunk");
        Path mergeFile = Files.createDirectories(tempRoot.resolve("merge"))
                .resolve(session.getUploadId() + ".mp4");
        Files.writeString(mergeFile, "merged");

        when(mapper.selectCleanupCandidates(3, 100))
                .thenReturn(List.of(session), List.of());
        when(mapper.claimCleanup(8L, 4, 3, 30)).thenReturn(1);
        when(mapper.finishCleanup(8L, 5)).thenReturn(1);
        UploadCleanupJob job = new UploadCleanupJob(mapper, redis, properties);
        try {
            job.cleanupExpiredSessions();
        } finally {
            job.shutdown();
        }

        assertFalse(Files.exists(chunkDirectory));
        assertFalse(Files.exists(mergeFile));
        verify(redis).delete("upload:chunk:" + session.getUploadId());
        verify(redis).delete("upload:info:" + session.getUploadId());
        verify(mapper).finishCleanup(8L, 5);
    }
}
