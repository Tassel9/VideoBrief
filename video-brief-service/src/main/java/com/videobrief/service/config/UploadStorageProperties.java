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
}
