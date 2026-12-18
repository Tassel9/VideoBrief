package com.example.server.controller;

import com.example.server.dto.*;
import com.example.server.service.AuthService;
import com.example.server.exception.BusinessException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class UserControllerTest {
    @Test
    void loginReturnsPublicUserAndSessionWithoutPassword() throws Exception {
        AuthService auth = mock(AuthService.class);
        AuthRequest request = new AuthRequest("alice", "secret", null);
        when(auth.login(request)).thenReturn(new AuthResponse(200, "ok",
                new AuthResponse.UserInfo(7L, "alice", "Alice", null, "USER"), "session"));
        var result = new UserController(auth).login(request);
        assertEquals(0, result.code());
        assertEquals("session", result.data().token());
        assertFalse(new ObjectMapper().writeValueAsString(result.data()).contains("password"));
    }

    @Test
    void registrationConflictIsReturnedAsBusinessFailure() {
        AuthService auth = mock(AuthService.class);
        AuthRequest request = new AuthRequest("alice", "secret123", null);
        when(auth.register(request)).thenReturn(new AuthResponse(409, "账号已存在", null, null));
        assertThrows(BusinessException.class, () -> new UserController(auth).register(request));
    }
}
