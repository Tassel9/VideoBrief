package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 字幕片段实体 (M3/M4)
 */
@Data
@TableName("transcript_segment")
public class TranscriptSegment {

    @TableId(type = IdType.AUTO)
    private Long id;
    private Long fileId;
    private Integer segmentIndex;
    private Double startTime;
    private Double endTime;
    private String content;
    private LocalDateTime gmtCreate;
}
