package com.videobrief.model.vo;

import lombok.Builder;
import lombok.Data;

import java.util.List;

@Data
@Builder
public class VideoContextVO {
    private Integer segmentIndex;
    private Long startMs;
    private Long endMs;
    private String transcript;
    private String ocrText;
    private List<String> evidenceIds;
    private String contextHash;
}
