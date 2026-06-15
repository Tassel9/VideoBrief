package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 全局文件对象实体 — 按文件 MD5 去重
 */
@Data
@TableName("file_object")
public class FileObject {

    @TableId(type = IdType.AUTO)
    private Long id;
    private String fileMd5;
    private String fileName;
    private Long fileSize;
    private String contentType;
    private String objectKey;
    private String bucket;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
