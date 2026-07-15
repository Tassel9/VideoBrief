package com.videobrief.api.controller;

import com.videobrief.common.R;
import com.videobrief.model.dto.ChunkCompleteDTO;
import com.videobrief.model.dto.ChunkInitDTO;
import com.videobrief.model.vo.ChunkInitVO;
import com.videobrief.model.vo.ChunkProgressVO;
import com.videobrief.model.vo.UploadResultVO;
import com.videobrief.service.ChunkUploadService;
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

/**
 * 分片上传控制器
 */
@Tag(name = "分片上传")
@Validated
@RestController
@RequestMapping("/api/videos/upload")
@RequiredArgsConstructor
public class ChunkUploadController {

    private final ChunkUploadService chunkUploadService;

    @Operation(summary = "初始化分片上传")
    @PostMapping("/init")
    public R<ChunkInitVO> init(@Valid @RequestBody ChunkInitDTO dto) {
        Long userId = getCurrentUserId();
        ChunkInitVO result = chunkUploadService.initUpload(userId, dto);
        return R.ok(result);
    }

    @Operation(summary = "上传分片")
    @PostMapping("/chunk")
    public R<Void> uploadChunk(
            @Parameter(description = "uploadId") @RequestParam("uploadId") String uploadId,
            @Parameter(description = "分片序号（从0开始）") @RequestParam("chunkIndex") int chunkIndex,
            @Parameter(description = "分片 MD5") @RequestParam("chunkMd5") String chunkMd5,
            @Parameter(description = "分片文件") @RequestParam("chunk") MultipartFile chunk) {

        Long userId = getCurrentUserId();
        try {
            chunkUploadService.uploadChunk(userId, uploadId, chunkIndex, chunkMd5,
                    chunk.getInputStream(), chunk.getSize());
        } catch (IOException e) {
            return R.fail("分片读取失败");
        }
        return R.ok();
    }

    @Operation(summary = "查询上传进度")
    @GetMapping("/progress")
    public R<ChunkProgressVO> progress(@RequestParam("uploadId") String uploadId) {
        Long userId = getCurrentUserId();
        ChunkProgressVO progress = chunkUploadService.getProgress(userId, uploadId);
        return R.ok(progress);
    }

    @Operation(summary = "完成合并")
    @PostMapping("/complete")
    public R<UploadResultVO> complete(@Valid @RequestBody ChunkCompleteDTO dto) {
        Long userId = getCurrentUserId();
        UploadResultVO result = chunkUploadService.completeUpload(userId, dto.getUploadId());
        return R.ok("上传完成", result);
    }

    private Long getCurrentUserId() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        return (Long) auth.getPrincipal();
    }
}
