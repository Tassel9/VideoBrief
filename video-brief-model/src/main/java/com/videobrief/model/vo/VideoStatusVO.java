package com.videobrief.model.vo;

import lombok.Builder;
import lombok.Data;

import java.util.List;

/**
 * 视频状态详情 VO
 */
@Data
@Builder
public class VideoStatusVO {

    private Long taskId;
    private String status;
    private String currentStep;
    private Integer progress;
    private Integer retryCount;
    private String errorMsg;

    // 成功后填充
    private List<TranscriptVO> transcript;
    private SummaryVO summary;

    @Data
    @Builder
    public static class TranscriptVO {
        private Integer segmentIndex;
        private Double startTime;
        private Double endTime;
        private String content;
    }

    @Data
    @Builder
    public static class SummaryVO {
        private String summary;
        private List<String> keywords;
        private List<ChapterVO> chapters;
    }

    @Data
    @Builder
    public static class ChapterVO {
        private String title;
        private Double start;
        private Double end;
        private String summary;
    }
}
