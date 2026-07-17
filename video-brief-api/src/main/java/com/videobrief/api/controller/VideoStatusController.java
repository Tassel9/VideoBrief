package com.videobrief.api.controller;

import com.videobrief.common.R;
import com.videobrief.model.vo.VideoStatusVO;
import com.videobrief.service.VideoStatusService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.*;

/**
 * 视频解析状态控制器
 */
@Tag(name = "解析状态")
@RestController
@RequestMapping("/api/videos")
@RequiredArgsConstructor
public class VideoStatusController {

    private final VideoStatusService videoStatusService;

    @Operation(summary = "查询解析状态")
    @GetMapping("/{id}/status")
    public R<VideoStatusVO> getStatus(@PathVariable Long id) {
        return R.ok(videoStatusService.getStatus(userId(), id));
    }

    @Operation(summary = "手动重试解析")
    @PostMapping("/{id}/retry")
    public R<Void> retry(@PathVariable Long id) {
        videoStatusService.retry(userId(), id);
        return R.ok();
    }

    private Long userId() {
        return (Long) SecurityContextHolder.getContext().getAuthentication().getPrincipal();
    }
}
