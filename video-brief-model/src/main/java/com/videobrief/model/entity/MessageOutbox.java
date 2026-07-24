package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("message_outbox")
public class MessageOutbox {
    @TableId(type = IdType.AUTO)
    private Long id;
    private String eventKey;
    private String aggregateType;
    private Long aggregateId;
    private Integer aggregateVersion;
    private String eventType;
    private String exchangeName;
    private String routingKey;
    private String payloadJson;
    private String status;
    private Integer attemptCount;
    private LocalDateTime nextAttemptAt;
    private String leaseOwner;
    private String batchToken;
    private LocalDateTime leaseExpiresAt;
    private Integer version;
    private LocalDateTime publishedAt;
    private String lastError;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
