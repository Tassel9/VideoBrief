package com.videobrief.common;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class RTest {

    @Test
    void testOk() {
        R<Void> r = R.ok();
        assertEquals(200, r.getCode());
        assertEquals("success", r.getMsg());
        assertNull(r.getData());
    }

    @Test
    void testOkWithData() {
        R<String> r = R.ok("hello");
        assertEquals(200, r.getCode());
        assertEquals("hello", r.getData());
    }

    @Test
    void testFail() {
        R<Void> r = R.fail("error msg");
        assertEquals(400, r.getCode());
        assertEquals("error msg", r.getMsg());
    }

    @Test
    void testFailWithCode() {
        R<Void> r = R.fail(404, "not found");
        assertEquals(404, r.getCode());
        assertEquals("not found", r.getMsg());
    }

    @Test
    void testUnauthorized() {
        R<Void> r = R.unauthorized("token expired");
        assertEquals(401, r.getCode());
    }
}
