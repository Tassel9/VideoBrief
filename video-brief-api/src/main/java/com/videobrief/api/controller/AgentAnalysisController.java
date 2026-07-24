package com.videobrief.api.controller;

import com.videobrief.common.R;
import com.videobrief.model.dto.AnalysisCreateDTO;
import com.videobrief.model.vo.*;
import com.videobrief.service.AgentAnalysisService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.*;

import java.util.List;

@Tag(name = "V2 Agent 分析")
@RestController
@RequestMapping("/api/videos")
@RequiredArgsConstructor
public class AgentAnalysisController {
    private final AgentAnalysisService agentAnalysisService;

    @Operation(summary = "创建或复用 Agent 分析")
    @PostMapping("/{id}/analyses")
    public ResponseEntity<R<AnalysisCreateVO>> create(@PathVariable Long id,
                                                       @RequestHeader(value = "Idempotency-Key", required = false)
                                                       String idempotencyKey,
                                                       @Valid @RequestBody(required = false) AnalysisCreateDTO request) {
        AnalysisCreateVO result = agentAnalysisService.createAnalysis(userId(), id,
                request != null ? request : new AnalysisCreateDTO(), idempotencyKey);
        return ResponseEntity.status(HttpStatus.ACCEPTED).body(R.ok(result));
    }

    @Operation(summary = "查询 Agent 分析状态")
    @GetMapping("/{id}/analyses/{runId}")
    public R<AnalysisRunVO> status(@PathVariable Long id, @PathVariable Long runId) {
        return R.ok(agentAnalysisService.getRun(userId(), id, runId));
    }

    @Operation(summary = "查询结构化产物")
    @GetMapping("/{id}/analyses/{runId}/artifact")
    public R<VideoBriefArtifactV1> artifact(@PathVariable Long id, @PathVariable Long runId) {
        return R.ok(agentAnalysisService.getArtifact(userId(), id, runId));
    }

    @Operation(summary = "按时间范围查询多模态上下文")
    @GetMapping("/{id}/context")
    public R<List<VideoContextVO>> context(@PathVariable Long id,
                                            @RequestParam(defaultValue = "0") long startMs,
                                            @RequestParam(defaultValue = "9223372036854775807") long endMs) {
        return R.ok(agentAnalysisService.getContext(userId(), id, startMs, endMs));
    }

    @Operation(summary = "从 Checkpoint 恢复 Agent 分析")
    @PostMapping("/{id}/analyses/{runId}/retry")
    public R<Void> retry(@PathVariable Long id, @PathVariable Long runId) {
        agentAnalysisService.retry(userId(), id, runId);
        return R.ok();
    }

    private Long userId() {
        return (Long) SecurityContextHolder.getContext().getAuthentication().getPrincipal();
    }
}
