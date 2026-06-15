package com.videobrief.service.config;

import com.videobrief.service.mapper.UploadSessionMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * 上传会话清理任务 — 清理超时 24h 的未完成上传
 */
@Component
@EnableScheduling
@Slf4j
@RequiredArgsConstructor
public class UploadCleanupJob {

    private final UploadSessionMapper sessionMapper;
    private final StringRedisTemplate stringRedisTemplate;

    @Scheduled(cron = "0 0 3 * * ?") // 每天凌晨 3 点
    public void cleanupExpiredSessions() {
        log.info("Starting expired upload session cleanup...");
        int batchSize = 100;
        var sessions = sessionMapper.selectExpiredSessions(batchSize);
        for (var session : sessions) {
            try {
                // 标记为 ABANDONED
                sessionMapper.updateStatus(session.getUploadId(), "ABANDONED", "超时未完成");

                // 清理 Redis
                stringRedisTemplate.delete("upload:chunk:" + session.getUploadId());
                stringRedisTemplate.delete("upload:info:" + session.getUploadId());

                log.info("Cleaned up expired session: uploadId={}", session.getUploadId());
            } catch (Exception e) {
                log.error("Failed to cleanup session: uploadId={}", session.getUploadId(), e);
            }
        }
        log.info("Cleanup completed: {} sessions cleaned", sessions.size());
    }
}
