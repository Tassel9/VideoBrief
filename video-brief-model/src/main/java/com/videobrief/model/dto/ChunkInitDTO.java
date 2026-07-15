package com.videobrief.model.dto;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Positive;
import jakarta.validation.constraints.Size;
import lombok.Data;

/**
 * 分片上传初始化请求 DTO
 */
@Data
public class ChunkInitDTO {

    @NotBlank(message = "文件 MD5 不能为空")
    @Pattern(regexp = "^[a-fA-F0-9]{32}$", message = "MD5 格式不正确")
    private String fileMd5;

    @NotBlank(message = "文件名不能为空")
    @Size(max = 255, message = "文件名长度不能超过255")
    private String fileName;

    @Positive(message = "文件大小必须为正数")
    private Long fileSize;

    @Positive(message = "分片大小必须为正数")
    private Long chunkSize;

    private String contentType;

    @Size(max = 200, message = "视频标题长度不能超过200")
    private String videoTitle;

    /** 上传完成后是否自动触发默认分析。 */
    private Boolean autoAnalyze = true;
}
