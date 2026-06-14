package com.videobrief.common.utils;

import io.jsonwebtoken.Claims;
import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;

import javax.crypto.SecretKey;
import java.nio.charset.StandardCharsets;
import java.util.Date;
import java.util.Map;

/**
 * JWT 工具类
 */
public class JwtUtils {

    private static final int MIN_SECRET_BYTES = 32;

    private static volatile SecretKey key;
    private static volatile long accessExpireMillis;
    private static volatile long refreshExpireMillis;

    private JwtUtils() {
    }

    public static void configure(String secret, long accessExpireMillis, long refreshExpireMillis) {
        if (secret == null || secret.getBytes(StandardCharsets.UTF_8).length < MIN_SECRET_BYTES) {
            throw new IllegalArgumentException("JWT secret must be at least 32 bytes");
        }
        if (accessExpireMillis <= 0 || refreshExpireMillis <= 0) {
            throw new IllegalArgumentException("JWT expire duration must be positive");
        }
        JwtUtils.key = Keys.hmacShaKeyFor(secret.getBytes(StandardCharsets.UTF_8));
        JwtUtils.accessExpireMillis = accessExpireMillis;
        JwtUtils.refreshExpireMillis = refreshExpireMillis;
    }

    public static String createAccessToken(Long userId, String phone) {
        SecretKey secretKey = requireKey();
        return Jwts.builder()
                .claims(Map.of("userId", userId, "phone", phone))
                .subject(String.valueOf(userId))
                .issuedAt(new Date())
                .expiration(new Date(System.currentTimeMillis() + accessExpireMillis))
                .signWith(secretKey)
                .compact();
    }

    public static String createRefreshToken(Long userId) {
        SecretKey secretKey = requireKey();
        return Jwts.builder()
                .subject(String.valueOf(userId))
                .issuedAt(new Date())
                .expiration(new Date(System.currentTimeMillis() + refreshExpireMillis))
                .signWith(secretKey)
                .compact();
    }

    public static Claims parseToken(String token) {
        SecretKey secretKey = requireKey();
        return Jwts.parser()
                .verifyWith(secretKey)
                .build()
                .parseSignedClaims(token)
                .getPayload();
    }

    public static Long getUserId(String token) {
        return Long.valueOf(parseToken(token).getSubject());
    }

    public static boolean isExpired(String token) {
        try {
            return parseToken(token).getExpiration().before(new Date());
        } catch (Exception e) {
            return true;
        }
    }

    private static SecretKey requireKey() {
        SecretKey secretKey = key;
        if (secretKey == null) {
            throw new IllegalStateException("JWT configuration has not been initialized");
        }
        return secretKey;
    }
}
