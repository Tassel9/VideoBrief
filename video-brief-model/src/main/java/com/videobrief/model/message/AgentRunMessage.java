package com.videobrief.model.message;

import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.io.Serial;
import java.io.Serializable;
import java.time.LocalDateTime;

@Data
@NoArgsConstructor
@AllArgsConstructor
public class AgentRunMessage implements Serializable {
    @Serial
    private static final long serialVersionUID = 1L;

    private int schemaVersion;
    private Long runId;
    private String trigger;
    private String eventKey;
    private LocalDateTime requestedAt;

    public static AgentRunMessage of(Long runId, String trigger) {
        return of(runId, trigger, null);
    }

    public static AgentRunMessage of(Long runId, String trigger, String eventKey) {
        return new AgentRunMessage(2, runId, trigger, eventKey, LocalDateTime.now());
    }
}
