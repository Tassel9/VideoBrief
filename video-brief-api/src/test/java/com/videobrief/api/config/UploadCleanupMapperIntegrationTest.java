package com.videobrief.api.config;

import com.videobrief.service.mapper.UploadSessionMapper;
import org.redisson.api.RedissonClient;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;

import java.util.Set;
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.NONE)
@ActiveProfiles("test")
class UploadCleanupMapperIntegrationTest {
    @MockBean
    RedissonClient redissonClient;

    @Autowired
    UploadSessionMapper mapper;
    @Autowired
    JdbcTemplate jdbc;

    @BeforeEach
    void clean() {
        jdbc.update("DELETE FROM upload_session");
    }

    @Test
    void selectsExpiredStatesAndFencesCleaningTakeoverAndLateCompletion() {
        long merging = insert("old-merging", "MERGING", "NONE", 0, "DATEADD('HOUR', -2, CURRENT_TIMESTAMP)", "NULL");
        long active = insert("active-upload", "UPLOADING", "NONE", 0, "CURRENT_TIMESTAMP", "NULL");
        long retryable = insert("retryable-cleanup", "ABANDONED", "FAILED", 4,
                "DATEADD('HOUR', -2, CURRENT_TIMESTAMP)", "DATEADD('SECOND', -1, CURRENT_TIMESTAMP)");
        long takeover = insert("stale-cleaning", "ABANDONED", "CLEANING", 2,
                "DATEADD('HOUR', -2, CURRENT_TIMESTAMP)", "DATEADD('SECOND', -1, CURRENT_TIMESTAMP)");

        Set<Long> candidates = mapper.selectCleanupCandidates(1, 100).stream()
                .map(session -> session.getId()).collect(Collectors.toSet());
        assertTrue(candidates.contains(merging));
        assertTrue(candidates.contains(retryable));
        assertTrue(candidates.contains(takeover));
        assertFalse(candidates.contains(active));

        assertEquals(1, mapper.claimCleanup(merging, 0, 1, 30));
        assertEquals(0, mapper.finishCleanup(merging, 0));
        assertEquals(1, mapper.finishCleanup(merging, 1));

        assertEquals(1, mapper.claimCleanup(retryable, 4, 1, 30));
        assertEquals(1, mapper.finishCleanup(retryable, 5));

        assertEquals(1, mapper.claimCleanup(takeover, 2, 1, 30));
        assertEquals(0, mapper.finishCleanup(takeover, 2));
        assertEquals(1, mapper.finishCleanup(takeover, 3));
    }

    private long insert(String uploadId, String status, String cleanupStatus, int version,
                        String modifiedExpression, String nextAttemptExpression) {
        jdbc.update("INSERT INTO upload_session(upload_id,user_id,file_md5,file_name,file_size,chunk_size," +
                        "total_chunks,auto_analyze,version,cleanup_status,cleanup_attempt_count," +
                        "cleanup_next_attempt_at,status,gmt_create,gmt_modified) VALUES (?,1,?, 'v.mp4',128,64,2," +
                        "TRUE,?,?,0," + nextAttemptExpression + ",?,CURRENT_TIMESTAMP," + modifiedExpression + ")",
                uploadId, uploadId.replace("-", ""), version, cleanupStatus, status);
        return jdbc.queryForObject("SELECT id FROM upload_session WHERE upload_id=?", Long.class, uploadId);
    }
}
