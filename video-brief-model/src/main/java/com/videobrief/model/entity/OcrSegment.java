package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("ocr_segment")
public class OcrSegment {
    @TableId(type = IdType.AUTO)
    private Long id;
    private Long fileId;
    private Integer frameIndex;
    private Long timestampMs;
    private String frameObjectKey;
    private String content;
    private Double confidence;
    private LocalDateTime gmtCreate;
}
