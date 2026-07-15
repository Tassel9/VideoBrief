package com.videobrief.model.dto;

import jakarta.validation.constraints.Size;
import lombok.Data;

import java.util.List;

@Data
public class AnalysisCreateDTO {
    @Size(max = 500, message = "分析目标长度不能超过500")
    private String goal;
    private List<String> artifactTypes;
    private Boolean force = false;
}
