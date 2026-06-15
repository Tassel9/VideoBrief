package com.videobrief.model.dto;

import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.Size;
import lombok.Data;

/**
 * 视频分页查询 DTO
 */
@Data
public class VideoPageQueryDTO {

    @Min(value = 1, message = "页码最小为1")
    private Integer page = 1;

    @Min(value = 1, message = "每页大小最小为1")
    private Integer size = 20;

    @Size(max = 200, message = "关键字长度不能超过200")
    private String keyword;
}
