package com.videobrief.common.exception;

import lombok.Getter;

/**
 * 业务异常
 */
@Getter
public class BizException extends RuntimeException {
    private static final int DEFAULT_CODE = 400;

    private final Integer code;

    public BizException(String message) {
        super(message);
        this.code = DEFAULT_CODE;
    }

    public BizException(Integer code, String message) {
        super(message);
        this.code = code;
    }
}
