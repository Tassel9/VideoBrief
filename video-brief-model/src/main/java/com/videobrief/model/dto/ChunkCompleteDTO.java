package com.videobrief.model.dto;

import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import lombok.Data;

/**
 * 分片完成请求 DTO
 */
@Data
public class ChunkCompleteDTO {

    @NotBlank(message = "uploadId 不能为空")
    private String uploadId;
}
