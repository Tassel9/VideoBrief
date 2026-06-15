package com.videobrief.model.vo;

import lombok.Builder;
import lombok.Data;

/**
 * 上传结果视图对象
 */
@Data
@Builder
public class UploadResultVO {

    private Long userVideoId;
    private Long fileId;
    private Long taskId;
    private String fileMd5;
    private String fileName;
    private Long fileSize;
    private String status;
    private Boolean reused;
}
