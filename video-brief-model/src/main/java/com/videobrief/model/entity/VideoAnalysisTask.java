package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import com.baomidou.mybatisplus.annotation.Version;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 视频解析任务实体
 */
@Data
@TableName("video_analysis_task")
public class VideoAnalysisTask {

    @TableId(type = IdType.AUTO)
    private Long id;
    private Long fileId;
    private Long userVideoId;
    private String status;
    private String currentStep;
    private Integer progress;
    private Integer retryCount;
    private String errorMsg;
    private String pipelineVersion;
    private String qualityStatus;
    private String contextVersion;
    private String leaseOwner;
    private LocalDateTime leaseExpiresAt;
    @Version
    private Integer version;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
