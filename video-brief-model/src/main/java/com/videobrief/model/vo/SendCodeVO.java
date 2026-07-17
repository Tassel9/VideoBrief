package com.videobrief.model.vo;

import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

@Data
@NoArgsConstructor
@AllArgsConstructor
public class SendCodeVO {
    private String mockCode;

    public static SendCodeVO hidden() {
        return new SendCodeVO(null);
    }
}
