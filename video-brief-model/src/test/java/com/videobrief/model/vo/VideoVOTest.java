package com.videobrief.model.vo;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;

import static org.junit.jupiter.api.Assertions.*;

/**
 * VideoVO 视图对象测试
 */
@DisplayName("VideoVO 视图对象")
class VideoVOTest {

    @Test
    @DisplayName("文件大小为 null 时返回 0MB")
    void shouldReturnZeroWhenFileSizeNull() {
        VideoVO vo = VideoVO.builder().fileSize(null).build();
        assertEquals(0L, vo.getFileSizeMB());
        assertEquals("0MB", vo.getFileSizeDisplay());
    }

    @Test
    @DisplayName("小于 1GB 文件显示 MB")
    void shouldDisplayMBWhenLessThan1GB() {
        VideoVO vo = VideoVO.builder().fileSize(100L * 1024 * 1024).build(); // 100MB
        assertEquals(100L, vo.getFileSizeMB());
        assertEquals("100MB", vo.getFileSizeDisplay());
    }

    @Test
    @DisplayName("大于等于 1GB 文件显示 GB")
    void shouldDisplayGBWhenAtLeast1GB() {
        VideoVO vo = VideoVO.builder().fileSize(1536L * 1024 * 1024).build(); // 1.5GB
        assertEquals(1536L, vo.getFileSizeMB());
        assertEquals("1.5GB", vo.getFileSizeDisplay());
    }

    @Test
    @DisplayName("builder 构造完整对象")
    void shouldBuildFullObject() {
        LocalDateTime now = LocalDateTime.now();
        VideoVO vo = VideoVO.builder()
                .id(1L)
                .fileName("test.mp4")
                .videoTitle("我的视频")
                .fileSize(1024L)
                .fileMd5("abc123")
                .contentType("video/mp4")
                .status("WAITING")
                .progress(50)
                .gmtCreate(now)
                .build();

        assertEquals(1L, vo.getId());
        assertEquals("test.mp4", vo.getFileName());
        assertEquals("我的视频", vo.getVideoTitle());
        assertEquals("WAITING", vo.getStatus());
        assertEquals(50, vo.getProgress());
        assertEquals(now, vo.getGmtCreate());
    }
}
