package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 视频摘要实体 (M4)
 */
@Data
@TableName("video_summary")
public class VideoSummary {

    @TableId(type = IdType.AUTO)
    private Long id;
    private Long fileId;
    private String summary;
    private String keywords;
    private String chapters; // JSON 数组
    private String promptVersion;
    private String modelName;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
