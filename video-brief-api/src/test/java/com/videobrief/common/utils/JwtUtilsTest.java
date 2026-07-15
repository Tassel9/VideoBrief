package com.videobrief.common.utils;

import io.jsonwebtoken.Claims;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class JwtUtilsTest {

    private static final String TEST_SECRET = "videobrief-test-jwt-secret-min-length-256-bits!!";

    @BeforeEach
    void setUp() {
        JwtUtils.configure(TEST_SECRET, 1000L * 60 * 60, 1000L * 60 * 60 * 24);
    }

    @Test
    void testCreateAndParseAccessToken() {
        String token = JwtUtils.createAccessToken(1L, "13800138000");
        assertNotNull(token);
        assertFalse(JwtUtils.isExpired(token));
        
        Claims claims = JwtUtils.parseToken(token);
        assertEquals("1", claims.getSubject());
        assertEquals("13800138000", claims.get("phone"));
        assertEquals(1L, JwtUtils.getUserId(token));
    }

    @Test
    void testCreateRefreshToken() {
        String token = JwtUtils.createRefreshToken(1L);
        assertNotNull(token);
        assertEquals(1L, JwtUtils.getUserId(token));
    }

    @Test
    void testExpiredToken() {
        String fakeExpiredToken = "eyJhbGciOiJIUzI1NiJ9."
                + "eyJzdWIiOiIxIiwiaWF0IjoxNTE2MjM5MDIyLCJleHAiOjE1MTYyMzkwMjJ9.invalid";
        assertTrue(JwtUtils.isExpired(fakeExpiredToken));
    }

    @Test
    void testInvalidToken() {
        assertTrue(JwtUtils.isExpired("invalid.token.here"));
    }
}
