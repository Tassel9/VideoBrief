package com.example.server.service;

import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;

@Service
public class MediaListCacheService {

    private final StringRedisTemplate redisTemplate;

    public MediaListCacheService(StringRedisTemplate redisTemplate) {
        this.redisTemplate = redisTemplate;
    }

    public void evictUserList(Long userId) {
        String cacheKey = userListKey(userId);
        try {
            redisTemplate.delete(cacheKey);
            System.out.println("Media list cache evicted: " + cacheKey);
        } catch (Exception e) {
            System.err.println("Media list cache eviction failed: " + cacheKey + " - " + e.getMessage());
        }
    }

    public String userListKey(Long userId) {
        return "media:list:user:" + (userId == null ? "anon" : userId);
    }
}
