package com.videobrief.api.controller;

import com.videobrief.common.R;
import com.videobrief.model.dto.VideoPageQueryDTO;
import com.videobrief.model.dto.VideoUploadDTO;
import com.videobrief.model.vo.UploadResultVO;
import com.videobrief.model.vo.VideoVO;
import com.videobrief.service.VideoUploadService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.Parameter;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.validation.annotation.Validated;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.io.InputStream;
import java.util.List;

/**
 * 视频控制器 — 上传、列表、详情
 */
@Tag(name = "视频模块")
@Validated
@RestController
@RequestMapping("/api/videos")
@RequiredArgsConstructor
public class VideoController {

    private final VideoUploadService videoUploadService;

    @Operation(summary = "普通上传视频")
    @PostMapping("/upload")
    public R<UploadResultVO> upload(
            @Parameter(description = "视频文件") @RequestParam("file") MultipartFile file,
            @Parameter(description = "MD5（前端计算）") @RequestParam("fileMd5") String fileMd5,
            @Parameter(description = "文件名") @RequestParam(value = "fileName", required = false) String fileName,
            @Parameter(description = "视频标题") @RequestParam(value = "videoTitle", required = false) String videoTitle,
            @Parameter(description = "上传后自动分析") @RequestParam(value = "autoAnalyze", defaultValue = "true") boolean autoAnalyze) {

        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        Long userId = (Long) auth.getPrincipal();

        // 构建 DTO
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5(fileMd5);
        dto.setFileName(fileName != null ? fileName : file.getOriginalFilename());
        dto.setFileSize(file.getSize());
        dto.setContentType(file.getContentType());
        dto.setVideoTitle(videoTitle);
        dto.setAutoAnalyze(autoAnalyze);

        // 再校验一次
        dto.setFileMd5(dto.getFileMd5());
        dto.setFileName(dto.getFileName());
        dto.setFileSize(dto.getFileSize());
        dto.setContentType(dto.getContentType());

        try (InputStream inputStream = file.getInputStream()) {
            UploadResultVO result = videoUploadService.createOrReuseVideo(userId, dto, inputStream);
            return R.ok("上传成功", result);
        } catch (IOException e) {
            return R.fail("文件读取失败");
        }
    }

    @Operation(summary = "我的视频列表")
    @GetMapping
    public R<List<VideoVO>> listVideos(@Valid VideoPageQueryDTO query) {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        Long userId = (Long) auth.getPrincipal();

        List<VideoVO> videos = videoUploadService.listVideos(
                userId, query.getPage(), query.getSize(), query.getKeyword());
        return R.ok(videos);
    }

    @Operation(summary = "视频详情")
    @GetMapping("/{id}")
    public R<VideoVO> getDetail(@PathVariable Long id) {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        Long userId = (Long) auth.getPrincipal();

        VideoVO video = videoUploadService.getVideoDetail(userId, id);
        return R.ok(video);
    }
}
