package com.videobrief.api.controller;

import com.videobrief.common.R;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.model.vo.VideoStatusVO;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.security.core.Authentication;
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

    private final VideoAnalysisTaskMapper taskMapper;
    private final RabbitTemplate rabbitTemplate;

    @Operation(summary = "查询解析状态")
    @GetMapping("/{id}/status")
    public R<VideoStatusVO> getStatus(@PathVariable Long id) {
        // id = user_video.id，需要校验权限并由 service 处理
        // 简化实现：查询 task
        VideoAnalysisTask task = taskMapper.selectById(id);
        if (task == null) {
            // 尝试通过 user_video 查 task
            task = taskMapper.selectList(null).stream()
                    .filter(t -> t.getUserVideoId().equals(id))
                    .findFirst().orElse(null);
        }
        if (task == null) {
            return R.fail("任务不存在");
        }

        VideoStatusVO vo = VideoStatusVO.builder()
                .taskId(task.getId())
                .status(task.getStatus())
                .currentStep(task.getCurrentStep())
                .progress(task.getProgress())
                .retryCount(task.getRetryCount())
                .errorMsg(task.getErrorMsg())
                .build();
        return R.ok(vo);
    }

    @Operation(summary = "手动重试解析")
    @PostMapping("/{id}/retry")
    public R<Void> retry(@PathVariable Long id) {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        Long userId = (Long) auth.getPrincipal();

        VideoAnalysisTask task = taskMapper.selectById(id);
        if (task == null) {
            task = taskMapper.selectList(null).stream()
                    .filter(t -> t.getUserVideoId().equals(id))
                    .findFirst().orElse(null);
        }
        if (task == null) {
            return R.fail("任务不存在");
        }
        if (!"FAILED".equals(task.getStatus())) {
            return R.fail("只有失败的任务可以重试");
        }

        // 重置为 WAITING 并重新投递
        task.setStatus("WAITING");
        task.setErrorMsg(null);
        taskMapper.updateById(task);

        rabbitTemplate.convertAndSend(
                VideoAnalysisQueueConfig.EXCHANGE,
                VideoAnalysisQueueConfig.ROUTING_KEY,
                task.getId());

        return R.ok();
    }
}
