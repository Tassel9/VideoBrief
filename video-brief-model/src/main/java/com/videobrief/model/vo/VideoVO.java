package com.videobrief.model.vo;

import lombok.Builder;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 视频视图对象
 */
@Data
@Builder
public class VideoVO {

    private Long id;
    private String fileName;
    private String videoTitle;
    private Long fileSize;
    private String fileMd5;
    private String contentType;
    private String status;
    private String currentStep;
    private Integer progress;
    private Integer retryCount;
    private String errorMsg;
    private LocalDateTime gmtCreate;

    public Long getFileSizeMB() {
        if (fileSize == null) return 0L;
        return fileSize / (1024 * 1024);
    }

    public String getFileSizeDisplay() {
        long mb = getFileSizeMB();
        if (mb == 0) return "0MB";
        if (mb < 1024) return mb + "MB";
        return String.format("%.1fGB", mb / 1024.0);
    }
}
