package com.videobrief.model.vo;

import lombok.AllArgsConstructor;
import lombok.Data;

@Data
@AllArgsConstructor
public class AdmissionErrorVO {
    private String reason;
    private Long retryAfterSeconds;
}
