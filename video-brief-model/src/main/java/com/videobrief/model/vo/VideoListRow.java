package com.videobrief.model.vo;

import lombok.Data;

import java.time.LocalDateTime;

@Data
public class VideoListRow {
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
}
