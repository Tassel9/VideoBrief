package com.videobrief.model.dto;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Positive;
import jakarta.validation.constraints.Size;
import lombok.Data;

/**
 * 视频上传请求 DTO
 */
@Data
public class VideoUploadDTO {

    @NotBlank(message = "文件 MD5 不能为空")
    @Pattern(regexp = "^[a-fA-F0-9]{32}$", message = "MD5 格式不正确")
    private String fileMd5;

    @NotBlank(message = "文件名不能为空")
    @Size(max = 255, message = "文件名长度不能超过255")
    private String fileName;

    @Positive(message = "文件大小必须为正数")
    private Long fileSize;

    @Size(max = 100, message = "MIME 类型长度不能超过100")
    private String contentType;

    @Size(max = 200, message = "视频标题长度不能超过200")
    private String videoTitle;

    private Boolean autoAnalyze = true;
}
