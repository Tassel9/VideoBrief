package com.videobrief.service.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

/**
 * 上传存储配置
 */
@Data
@Component
@ConfigurationProperties(prefix = "videobrief.upload")
public class UploadStorageProperties {

    /** 默认分片大小 */
    private long chunkSize = 5 * 1024 * 1024L; // 5MB

    /** 最大文件大小 */
    private long maxFileSize = 2L * 1024 * 1024 * 1024; // 2GB

    /** 临时文件目录 */
    private String tempDir = System.getProperty("java.io.tmpdir") + "/videobrief/upload";

    /** 清理超时（小时） */
    private int cleanupHours = 24;

    private int maxConcurrent = 2;
    private long tempCapacity = 10L * 1024 * 1024 * 1024;
    private long tempReserve = 1024L * 1024 * 1024;
    private int reservationLeaseSeconds = 120;
    private int cleanupBatchSize = 100;
    private int cleanupLeaseSeconds = 300;
    private int cleanupScanIntervalSeconds = 60;
    private int cleanupRetryBaseSeconds = 60;
    private int cleanupRetryMaxSeconds = 3600;
    private int orphanMinAgeHours = 24;
    private int orphanScanIntervalMinutes = 60;
    private String ffprobePath = "ffprobe";
    private int ffprobeTimeoutSeconds = 30;
    private boolean cleanupEnabled = true;
}
