package com.videobrief.model.vo;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

/**
 * UploadResultVO 视图对象测试
 */
@DisplayName("UploadResultVO 视图对象")
class UploadResultVOTest {

    @Test
    @DisplayName("新文件上传 reused=false")
    void shouldIndicateNewFile() {
        UploadResultVO vo = UploadResultVO.builder()
                .userVideoId(1L)
                .fileId(1L)
                .taskId(1L)
                .fileMd5("abc123")
                .fileName("test.mp4")
                .fileSize(1024L)
                .status("WAITING")
                .reused(false)
                .build();

        assertFalse(vo.getReused());
        assertEquals("WAITING", vo.getStatus());
    }

    @Test
    @DisplayName("复用已有文件 reused=true")
    void shouldIndicateReusedFile() {
        UploadResultVO vo = UploadResultVO.builder()
                .userVideoId(2L)
                .fileId(1L)
                .taskId(1L)
                .fileMd5("abc123")
                .fileName("test.mp4")
                .fileSize(1024L)
                .status("SUCCESS")
                .reused(true)
                .build();

        assertTrue(vo.getReused());
        assertEquals("SUCCESS", vo.getStatus());
    }
}
