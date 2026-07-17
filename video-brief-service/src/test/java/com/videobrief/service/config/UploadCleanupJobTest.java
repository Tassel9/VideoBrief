package com.videobrief.service.config;

import com.videobrief.model.entity.UploadSession;
import com.videobrief.service.mapper.UploadSessionMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.data.redis.core.StringRedisTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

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

    @Test
    void drainsMoreThanOneHundredCandidatesInOneRun() {
        UploadSessionMapper mapper = mock(UploadSessionMapper.class);
        StringRedisTemplate redis = mock(StringRedisTemplate.class);
        UploadStorageProperties properties = new UploadStorageProperties();
        properties.setTempDir(tempRoot.toString());
        properties.setCleanupHours(1);
        properties.setCleanupLeaseSeconds(30);
        List<UploadSession> first = sessions(1, 100);
        List<UploadSession> second = sessions(101, 50);
        when(mapper.selectCleanupCandidates(1, 100)).thenReturn(first, second);
        when(mapper.claimCleanup(anyLong(), eq(0), eq(1), eq(30))).thenReturn(1);
        when(mapper.finishCleanup(anyLong(), eq(1))).thenReturn(1);
        UploadCleanupJob job = new UploadCleanupJob(mapper, redis, properties);
        try {
            job.cleanupExpiredSessions();
        } finally {
            job.shutdown();
        }

        verify(mapper, times(150)).claimCleanup(anyLong(), eq(0), eq(1), eq(30));
        verify(mapper, times(150)).finishCleanup(anyLong(), eq(1));
    }

    @Test
    void traversalCandidateCannotDeleteOutsideTempRootAndBecomesRetryable() throws Exception {
        UploadSessionMapper mapper = mock(UploadSessionMapper.class);
        StringRedisTemplate redis = mock(StringRedisTemplate.class);
        UploadStorageProperties properties = new UploadStorageProperties();
        properties.setTempDir(tempRoot.toString());
        properties.setCleanupHours(1);
        properties.setCleanupLeaseSeconds(30);
        UploadSession session = new UploadSession();
        session.setId(9L);
        session.setUploadId("../protected");
        session.setVersion(2);
        session.setCleanupAttemptCount(0);
        Path protectedFile = Files.writeString(tempRoot.getParent().resolve("protected"), "keep");
        when(mapper.selectCleanupCandidates(1, 100)).thenReturn(List.of(session));
        when(mapper.claimCleanup(9L, 2, 1, 30)).thenReturn(1);
        when(mapper.failCleanup(eq(9L), eq(3), anyInt(), contains("unsafe"))).thenReturn(1);
        UploadCleanupJob job = new UploadCleanupJob(mapper, redis, properties);
        try {
            job.cleanupExpiredSessions();
        } finally {
            job.shutdown();
        }

        assertTrue(Files.exists(protectedFile));
        verify(mapper).failCleanup(eq(9L), eq(3), anyInt(), contains("unsafe"));
        verify(mapper, never()).finishCleanup(anyLong(), anyInt());
    }

    @Test
    void renewsCleanupLeaseWhileSlowDeletionIsStillRunning() {
        UploadSessionMapper mapper = mock(UploadSessionMapper.class);
        StringRedisTemplate redis = mock(StringRedisTemplate.class);
        UploadStorageProperties properties = new UploadStorageProperties();
        properties.setTempDir(tempRoot.toString());
        properties.setCleanupHours(1);
        properties.setCleanupLeaseSeconds(3);
        UploadSession session = new UploadSession();
        session.setId(10L);
        session.setUploadId("slow-cleanup");
        session.setVersion(6);
        session.setCleanupAttemptCount(0);
        when(mapper.selectCleanupCandidates(1, 100)).thenReturn(List.of(session));
        when(mapper.claimCleanup(10L, 6, 1, 3)).thenReturn(1);
        when(mapper.finishCleanup(10L, 7)).thenReturn(1);
        AtomicBoolean delayed = new AtomicBoolean();
        doAnswer(invocation -> {
            if (delayed.compareAndSet(false, true)) Thread.sleep(1_250);
            return true;
        }).when(redis).delete(anyString());

        UploadCleanupJob job = new UploadCleanupJob(mapper, redis, properties);
        try {
            job.cleanupExpiredSessions();
        } finally {
            job.shutdown();
        }

        verify(mapper, atLeastOnce()).renewCleanup(10L, 7, 3);
        verify(mapper).finishCleanup(10L, 7);
    }

    private List<UploadSession> sessions(int start, int count) {
        List<UploadSession> values = new ArrayList<>();
        for (int value = start; value < start + count; value++) {
            UploadSession session = new UploadSession();
            session.setId((long) value);
            session.setUploadId("expired-" + value);
            session.setVersion(0);
            session.setCleanupAttemptCount(0);
            values.add(session);
        }
        return values;
    }
}
