package com.videobrief.worker.service;

import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.List;

/**
 * ASR 语音识别服务（mock 实现）
 * 产出字幕片段，供 M3 链路验证使用
 */
@Service
@Slf4j
public class AsrService {

    /**
     * 对音频进行语音识别（mock）
     *
     * @param audioPath     音频文件路径
     * @param audioDuration 音频时长（秒）
     * @param segmentLength 每段字幕时长（秒），默认 30s
     * @return 字幕片段列表
     */
    public List<TranscriptSegment> transcribe(String audioPath, double audioDuration, int segmentLength) {
        log.info("ASR transcribe (mock): audio={}, duration={}s", audioPath, audioDuration);
        try {
            // 模拟 ASR 耗时
            Thread.sleep(800);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }

        List<TranscriptSegment> segments = new ArrayList<>();
        int totalSegments = (int) Math.ceil(audioDuration / segmentLength);
        for (int i = 0; i < totalSegments; i++) {
            double start = i * segmentLength;
            double end = Math.min((i + 1) * segmentLength, audioDuration);
            segments.add(new TranscriptSegment(i, start, end,
                    "这是第 " + (i + 1) + " 段字幕的 mock 内容，包含了一些中文文本用于测试。"));
        }
        return segments;
    }

    /**
     * 字幕片段数据类
     */
    public record TranscriptSegment(int segmentIndex, double startTime, double endTime, String content) {}
}
