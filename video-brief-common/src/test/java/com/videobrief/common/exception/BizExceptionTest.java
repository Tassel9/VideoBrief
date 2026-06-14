package com.videobrief.common.exception;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class BizExceptionTest {

    @Test
    void testDefaultCode() {
        BizException e = new BizException("error");
        assertEquals(400, e.getCode());
        assertEquals("error", e.getMessage());
    }

    @Test
    void testCustomCode() {
        BizException e = new BizException(409, "conflict");
        assertEquals(409, e.getCode());
        assertEquals("conflict", e.getMessage());
    }
}
