package com.videobrief.worker.service;

import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

/**
 * FFmpeg 音频提取服务（mock 实现，M3 阶段不真实调用 FFmpeg）
 */
@Service
@Slf4j
public class FfmpegService {

    /**
     * 从视频中提取音频（mock：模拟耗时）
     *
     * @param videoObjectKey MinIO 对象 key
     * @param outputPath     输出音频路径
     * @return 音频时长（秒）
     */
    public double extractAudio(String videoObjectKey, String outputPath) {
        log.info("FFmpeg extract audio (mock): video={}, output={}", videoObjectKey, outputPath);
        try {
            // 模拟 FFmpeg 耗时 (10-30s)
            Thread.sleep(500);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        // Mock 返回 300 秒 (5分钟) 音频
        return 300.0;
    }

    /**
     * 获取音频时长
     */
    public double getAudioDuration(String audioPath) {
        return 300.0; // mock
    }
}
