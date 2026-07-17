package com.videobrief.model.message;

import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.io.Serializable;
import java.time.LocalDateTime;

@Data
@NoArgsConstructor
@AllArgsConstructor
public class VideoParseRequestedV2 implements Serializable {
    private Integer schemaVersion;
    private Long taskId;
    private Long fileId;
    private String trigger;
    private String idempotencyKey;
    private LocalDateTime occurredAt;

    public static VideoParseRequestedV2 of(Long taskId, Long fileId, String trigger) {
        return new VideoParseRequestedV2(2, taskId, fileId, trigger,
                "parse:" + taskId + ":" + fileId, LocalDateTime.now());
    }

    public static VideoParseRequestedV2 of(Long taskId, Long fileId, String trigger,
                                           String eventKey) {
        return new VideoParseRequestedV2(2, taskId, fileId, trigger, eventKey, LocalDateTime.now());
    }
}
