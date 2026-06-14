package com.videobrief.common;

import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.io.Serializable;

/**
 * 统一响应体
 */
@Data
@NoArgsConstructor
@AllArgsConstructor
public class R<T> implements Serializable {
    private static final long serialVersionUID = 1L;
    private static final int SUCCESS_CODE = 200;
    private static final int DEFAULT_FAIL_CODE = 400;
    private static final int UNAUTHORIZED_CODE = 401;
    private static final String SUCCESS_MESSAGE = "success";

    private Integer code;
    private String msg;
    private T data;

    public static <T> R<T> ok() {
        return new R<>(SUCCESS_CODE, SUCCESS_MESSAGE, null);
    }

    public static <T> R<T> ok(T data) {
        return new R<>(SUCCESS_CODE, SUCCESS_MESSAGE, data);
    }

    public static <T> R<T> ok(String msg, T data) {
        return new R<>(SUCCESS_CODE, msg, data);
    }

    public static <T> R<T> fail(String msg) {
        return new R<>(DEFAULT_FAIL_CODE, msg, null);
    }

    public static <T> R<T> fail(Integer code, String msg) {
        return new R<>(code, msg, null);
    }

    public static <T> R<T> unauthorized(String msg) {
        return new R<>(UNAUTHORIZED_CODE, msg, null);
    }
}
