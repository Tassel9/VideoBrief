package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("video_context_segment")
public class VideoContextSegment {
    @TableId(type = IdType.AUTO)
    private Long id;
    private Long fileId;
    private Integer segmentIndex;
    private Long startMs;
    private Long endMs;
    private String transcript;
    private String ocrText;
    /** JSON string array. */
    private String evidenceIds;
    private String contextHash;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
