package com.example.server.service;

import org.redisson.api.RedissonClient;
import org.redisson.client.RedisException;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;

/** Reservations belong to the single consumer process. MySQL retains waiting tasks across restarts. */
@Component
public class AnalysisReuseService {
    private final ConcurrentHashMap<String, String> active = new ConcurrentHashMap<>();
    private final String profile;
    private ReuseClaimCoordinator coordinator = this::reserveLocal;

    public AnalysisReuseService(@Value("${analysis.reuse.profile-version:v1}") String profile) {
        if (!profile.matches("[a-z0-9-]{1,24}")) {
            throw new IllegalArgumentException("解析配置版本须为 1 至 24 位小写字母、数字或连字符");
        }
        this.profile = profile;
    }

    @Autowired
    void configure(@Value("${analysis.reuse.coordinator:local}") String mode, RedissonClient redis,
                   JdbcTemplate jdbc, TransactionTemplate transaction) {
        if ("redisson".equals(mode)) coordinator = key -> reserveRedisson(key, redis, jdbc, transaction);
        else if (!"local".equals(mode)) throw new IllegalArgumentException("analysis.reuse.coordinator 须为 local 或 redisson");
    }

    String checkpointPrefix() {
        return "v1".equals(profile) ? "" : profile + ":";
    }

    public String contentScope(String contentHash) {
        return profile + ":" + contentHash;
    }

    public Reservation reserve(String key) {
        return coordinator.reserve(key);
    }

    private Reservation reserveLocal(String key) {
        String token = UUID.randomUUID().toString();
        register(key, token);
        return () -> active.remove(key, token);
    }

    private void register(String key, String token) {
        String owner = active.putIfAbsent(key, token);
        if (owner != null) throw new Busy(owner);
    }

    private Reservation reserveRedisson(String key, RedissonClient redis, JdbcTemplate jdbc, TransactionTemplate tx) {
        String token = UUID.randomUUID().toString();
        var lock = redis.getLock("dovid:reuse:claim:" + key);
        try {
            if (!lock.tryLock(300, 3000, TimeUnit.MILLISECONDS)) throw new Busy(token);
        } catch (RedisException | InterruptedException e) {
            if (e instanceof InterruptedException) Thread.currentThread().interrupt();
            throw new Busy(token);
        }
        String slot = key.startsWith("analysis:context-owner:") ? "asset_reuse_claim" : "report_reuse_claim";
        try {
            String id = TaskExecutionScope.currentTaskId();
            tx.executeWithoutResult(status -> {
                var owner = jdbc.queryForList("SELECT RIGHT(" + slot + ",36) FROM analysis_tasks WHERE status='RUNNING' AND "
                        + slot + " LIKE CONCAT(?,':',execution_version,':%') LIMIT 1", String.class, key);
                if (!owner.isEmpty()) throw new Busy(owner.getFirst());
                TaskExecutionScope.guardWrite();
                register(key, token);
                jdbc.update("UPDATE analysis_tasks SET " + slot + "=CONCAT(?,':',execution_version,':',?) WHERE task_id=?", key, token, id);
            });
            return () -> {
                try { jdbc.update("UPDATE analysis_tasks SET " + slot + "=NULL WHERE task_id=? AND RIGHT(" + slot + ",36)=?", id, token); }
                finally { active.remove(key, token); }
            };
        } catch (RuntimeException e) {
            active.remove(key, token);
            throw e;
        } finally {
            try { lock.unlock(); }
            catch (RedisException | IllegalMonitorStateException ignored) { /* The finite lease releases the lock. */ }
        }
    }

    boolean isActive(String token) {
        return active.containsValue(token);
    }

    private interface ReuseClaimCoordinator { Reservation reserve(String key); }

    public interface Reservation extends AutoCloseable {
        @Override
        void close();
    }

    public static final class Busy extends RuntimeException {
        private final String token;

        private Busy(String token) {
            super("相同内容正在处理，等待复用");
            this.token = token;
        }

        String token() {
            return token;
        }
    }
}
