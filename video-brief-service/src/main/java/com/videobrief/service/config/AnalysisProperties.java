package com.videobrief.service.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
@ConfigurationProperties(prefix = "videobrief.analysis")
public class AnalysisProperties {
    private String engine = "agent";
    private String provider = "mock";
    private String chatProvider = "mock";
    private String visionProvider = "mock";
    private String transcriptionProvider = "mock";
    private String pipelineVersion = "v2";
    private String promptVersion = "v2.0.0";
    private String modelProfile = "mock";
    private String visionModel = "gpt-4o-mini";
    private int audioSegmentSeconds = 600;
    private int contextWindowSeconds = 30;
    private double sceneThreshold = 0.30;
    private int minimumFrameIntervalSeconds = 2;
    private int fallbackFrameIntervalSeconds = 30;
    private int maxKeyframes = 600;
    private int maxPlanSteps = 8;
    private int maxReplans = 2;
    private int leaseSeconds = 120;
    private boolean mockFailUntilManualRetry = false;
    private String ffmpegPath = "ffmpeg";
    private String ffprobePath = "ffprobe";
    private String workDir = System.getProperty("java.io.tmpdir") + "/videobrief/analysis";
    private Executors executors = new Executors();

    @Data
    public static class Executors {
        private int mediaCore = 2;
        private int mediaMax = 4;
        private int mediaQueue = 32;
        private int aiCore = 4;
        private int aiMax = 8;
        private int aiQueue = 100;
        private int agentCore = 2;
        private int agentMax = 4;
        private int agentQueue = 50;
    }
}
