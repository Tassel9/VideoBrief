package com.videobrief.model.dto;

import jakarta.validation.ConstraintViolation;
import jakarta.validation.Validation;
import jakarta.validation.Validator;
import jakarta.validation.ValidatorFactory;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.Set;

import static org.junit.jupiter.api.Assertions.*;

/**
 * VideoUploadDTO 参数校验测试
 */
@DisplayName("VideoUploadDTO 参数校验")
class VideoUploadDTOTest {

    private static Validator validator;

    @BeforeAll
    static void setUp() {
        try (ValidatorFactory factory = Validation.buildDefaultValidatorFactory()) {
            validator = factory.getValidator();
        }
    }

    @Test
    @DisplayName("合法参数应通过校验")
    void shouldPassWithValidParams() {
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5("d41d8cd98f00b204e9800998ecf8427e");
        dto.setFileName("test.mp4");
        dto.setFileSize(1024L);
        dto.setContentType("video/mp4");

        Set<ConstraintViolation<VideoUploadDTO>> violations = validator.validate(dto);
        assertTrue(violations.isEmpty(), "合法参数不应有校验错误");
    }

    @Test
    @DisplayName("MD5为空应校验失败")
    void shouldFailWhenMd5Blank() {
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5("");
        dto.setFileName("test.mp4");
        dto.setFileSize(1024L);

        Set<ConstraintViolation<VideoUploadDTO>> violations = validator.validate(dto);
        assertFalse(violations.isEmpty(), "空MD5应校验失败");
    }

    @Test
    @DisplayName("MD5格式错误应校验失败")
    void shouldFailWhenMd5Invalid() {
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5("xyz"); // 不是32位hex
        dto.setFileName("test.mp4");
        dto.setFileSize(1024L);

        Set<ConstraintViolation<VideoUploadDTO>> violations = validator.validate(dto);
        assertFalse(violations.isEmpty(), "非法MD5应校验失败");
    }

    @Test
    @DisplayName("MD5大写字母应通过校验（正则不区分大小写）")
    void shouldPassWithUppercaseMd5() {
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5("D41D8CD98F00B204E9800998ECF8427E");
        dto.setFileName("test.mp4");
        dto.setFileSize(1024L);

        Set<ConstraintViolation<VideoUploadDTO>> violations = validator.validate(dto);
        assertTrue(violations.isEmpty(), "大写MD5应通过校验");
    }

    @Test
    @DisplayName("文件名为空应校验失败")
    void shouldFailWhenFileNameBlank() {
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5("d41d8cd98f00b204e9800998ecf8427e");
        dto.setFileName("");
        dto.setFileSize(1024L);

        Set<ConstraintViolation<VideoUploadDTO>> violations = validator.validate(dto);
        assertFalse(violations.isEmpty(), "空文件名应校验失败");
    }

    @Test
    @DisplayName("文件大小为零或负数应校验失败")
    void shouldFailWhenFileSizeNonPositive() {
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5("d41d8cd98f00b204e9800998ecf8427e");
        dto.setFileName("test.mp4");
        dto.setFileSize(0L);

        Set<ConstraintViolation<VideoUploadDTO>> violations = validator.validate(dto);
        assertFalse(violations.isEmpty(), "文件大小<=0应校验失败");
    }
}
