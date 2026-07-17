package com.videobrief.api;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.api.config.JsonAuthenticationEntryPoint;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.security.authentication.BadCredentialsException;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class AuthenticationEntryPointTest {
    @Test
    void returnsJson401() throws Exception {
        MockHttpServletResponse response = new MockHttpServletResponse();
        new JsonAuthenticationEntryPoint(new ObjectMapper()).commence(
                new MockHttpServletRequest(), response, new BadCredentialsException("bad"));

        assertEquals(401, response.getStatus());
        assertTrue(response.getContentType().startsWith("application/json"));
        assertTrue(response.getContentAsString().contains("\"code\":401"));
    }
}
