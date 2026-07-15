package com.videobrief.model.vo;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.util.ArrayList;
import java.util.List;

@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class VideoBriefArtifactV1 {
    @Builder.Default
    private String schemaVersion = "VideoBriefArtifactV1";
    private Long runId;
    private Long fileId;
    private String overview;
    @Builder.Default
    private List<Chapter> chapters = new ArrayList<>();
    @Builder.Default
    private List<EvidenceItem> keyPoints = new ArrayList<>();
    @Builder.Default
    private List<TimelineItem> timeline = new ArrayList<>();
    @Builder.Default
    private List<EvidenceItem> actionItems = new ArrayList<>();
    private Quality quality;

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class Chapter {
        private String title;
        private Long startMs;
        private Long endMs;
        private String summary;
        @Builder.Default
        private List<String> evidenceIds = new ArrayList<>();
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class EvidenceItem {
        private String text;
        @Builder.Default
        private List<String> evidenceIds = new ArrayList<>();
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class TimelineItem {
        private Long startMs;
        private Long endMs;
        private String event;
        @Builder.Default
        private List<String> evidenceIds = new ArrayList<>();
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class Quality {
        private String status;
        private Integer replanRounds;
        @Builder.Default
        private List<String> issues = new ArrayList<>();
    }
}
