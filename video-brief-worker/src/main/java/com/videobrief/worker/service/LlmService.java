package com.videobrief.worker.service;

import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.List;

/**
 * 大模型摘要服务（mock 实现）
 * M4 阶段完善 Prompt 约束和 JSON 校验
 */
@Service
@Slf4j
public class LlmService {

    /**
     * 生成全文摘要、关键词和章节（mock）
     *
     * @param segments 字幕片段列表
     * @return LLM 输出结果
     */
    public LlmOutput generateSummary(List<AsrService.TranscriptSegment> segments) {
        log.info("LLM generate summary (mock): segments={}", segments.size());
        try {
            Thread.sleep(600);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }

        List<String> keywords = List.of("测试", "mock", "视频解析", "摘要", "关键词");
        List<Chapter> chapters = new ArrayList<>();
        for (int i = 0; i < Math.min(3, segments.size()); i++) {
            var seg = segments.get(i);
            chapters.add(new Chapter(
                    "章节 " + (i + 1),
                    seg.startTime(),
                    seg.endTime(),
                    "这是第 " + (i + 1) + " 章的 mock 局部摘要"
            ));
        }

        return new LlmOutput(
                "这是一段 mock 全文摘要，概括了视频的主要内容。实际接入大模型后将生成真实摘要。",
                keywords,
                chapters,
                "mock-v1"
        );
    }

    public record LlmOutput(String summary, List<String> keywords, List<Chapter> chapters, String promptVersion) {}
    public record Chapter(String title, double start, double end, String summary) {}
}
