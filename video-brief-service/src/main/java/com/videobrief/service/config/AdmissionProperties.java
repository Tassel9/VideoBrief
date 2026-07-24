package com.videobrief.service.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
@ConfigurationProperties(prefix = "videobrief.admission")
public class AdmissionProperties {
    private String mode = "shadow";
    private boolean failClosed = true;
    private boolean samplerEnabled = false;
    private int requestLockWaitMs = 100;
    private int duplicateWaitMs = 2000;
    private int userLockWaitMs = 1000;
    private int userCapacity = 3;
    private double userRefillPerMinute = 1.0;
    private int globalCapacity = 20;
    private double globalRefillPerSecond = 2.0;
    private int maxNonTerminalPerUser = 3;
    private int maxPendingOutbox = 200;
    private int maxOldestOutboxSeconds = 60;
    private int maxParseQueueDepth = 20;
    private int maxAgentQueueDepth = 50;
    private long snapshotIntervalMs = 2000;
    private long snapshotMaxAgeMs = 5000;
    private String rabbitManagementUrl = "http://localhost:15672";

    public boolean disabled() {
        return "disabled".equalsIgnoreCase(mode);
    }

    public boolean shadow() {
        return "shadow".equalsIgnoreCase(mode);
    }

    public boolean enforced() {
        return "enforced".equalsIgnoreCase(mode);
    }
}
