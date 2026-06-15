package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 用户视频关联实体
 */
@Data
@TableName("user_video")
public class UserVideo {

    @TableId(type = IdType.AUTO)
    private Long id;
    private Long userId;
    private Long fileId;
    private String videoTitle;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
