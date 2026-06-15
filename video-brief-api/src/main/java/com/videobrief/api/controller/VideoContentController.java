package com.videobrief.api.controller;

import com.videobrief.common.R;
import com.videobrief.model.vo.VideoStatusVO;
import com.videobrief.service.VideoContentService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.*;

import java.util.List;

/**
 * 视频内容查询控制器 — 字幕、摘要、搜索
 */
@Tag(name = "视频内容")
@RestController
@RequestMapping("/api/videos")
@RequiredArgsConstructor
public class VideoContentController {

    private final VideoContentService videoContentService;

    @Operation(summary = "查询字幕")
    @GetMapping("/{id}/transcript")
    public R<List<VideoStatusVO.TranscriptVO>> getTranscript(@PathVariable Long id) {
        Long userId = getUserId();
        List<VideoStatusVO.TranscriptVO> transcript = videoContentService.getTranscript(userId, id);
        return R.ok(transcript);
    }

    @Operation(summary = "查询摘要")
    @GetMapping("/{id}/summary")
    public R<VideoStatusVO.SummaryVO> getSummary(@PathVariable Long id) {
        Long userId = getUserId();
        VideoStatusVO.SummaryVO summary = videoContentService.getSummary(userId, id);
        return R.ok(summary);
    }

    @Operation(summary = "搜索字幕")
    @GetMapping("/{id}/search")
    public R<List<VideoStatusVO.TranscriptVO>> search(
            @PathVariable Long id,
            @RequestParam("keyword") String keyword) {
        Long userId = getUserId();
        List<VideoStatusVO.TranscriptVO> results = videoContentService.searchTranscript(userId, id, keyword);
        return R.ok(results);
    }

    private Long getUserId() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        return (Long) auth.getPrincipal();
    }
}
