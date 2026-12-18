package com.example.server.controller;

import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.common.ErrorCode;
import com.example.server.exception.BusinessException;
import com.example.server.service.AuthService;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.core.io.FileSystemResource;
import org.springframework.core.io.Resource;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.io.File;
import java.io.IOException;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.TimeUnit; //导入时间单位

@RestController
@RequestMapping("/debug")
@ConditionalOnProperty(name = "app.debug.enabled", havingValue = "true")
public class DebugController {

    @Autowired
    private MediaFileMapper mediaFileMapper;


    @Autowired
    private com.example.server.service.TranscriptionTaskService transcriptionTasks;

    @Autowired
    private com.example.server.service.AnalysisDispatchService analysisDispatch;






    @Autowired
    private com.example.server.service.MediaWorkQuota mediaWorkQuota;

    // 异步提交视频分析
    @GetMapping("/ai")
    public String aiAnalyze(@RequestParam Long id,
                            @RequestAttribute(AuthService.REQUEST_USER_ID) Long userId) {
        MediaFile file = mediaFileMapper.selectById(id);
        requireOwner(file, userId);

        return switch (analysisDispatch.submit(file, "理解视频核心内容并生成结构化分析报告", null)) {
            case ACCEPTED -> "✅ 任务已保存，等待分析。";
            case DUPLICATE -> "任务已在后台运行，无需重复提交";
            case AT_CAPACITY -> throw new BusinessException(ErrorCode.RATE_LIMITED, "视频分析任务已满，请稍后再试");
            case FAILED -> "❌ 任务提交失败";
        };
    }

    //纯文字提取接口
    @GetMapping("/transcribe")
    public String transcribe(@RequestParam Long id,
                             @RequestAttribute(AuthService.REQUEST_USER_ID) Long userId) {
        MediaFile mediaFile = mediaFileMapper.selectById(id);
        requireOwner(mediaFile, userId);

        mediaWorkQuota.require(userId);
        // 调用异步服务
        if (!transcriptionTasks.queue(id)) return "任务已在后台运行，无需重复提交";
        try {
            transcriptionTasks.transcribe(id);
        } catch (java.util.concurrent.RejectedExecutionException busy) {
            transcriptionTasks.rejectQueued(id);
            return "⚠️ 任务队列已满，请稍后再试";
        }

        return "✅ 提取任务已后台运行！请稍后查看结果。";
    }

    //下载音频接口
    @GetMapping("/download")
    public ResponseEntity<Resource> download(@RequestParam Long id,
            @RequestAttribute(AuthService.REQUEST_USER_ID) Long userId) throws IOException {
        MediaFile mediaFile = mediaFileMapper.selectById(id);
        if (mediaFile == null) return ResponseEntity.notFound().build();
        if (mediaFile.getUserId() == null || !mediaFile.getUserId().equals(userId)) {
            return ResponseEntity.status(403).build();
        }

        mediaWorkQuota.require(userId);
        String inputPath = mediaFile.getFilePath();

        if (!inputPath.startsWith("http")) {
            if (!new File(inputPath).exists()) return ResponseEntity.notFound().build();
        }

        String outputMp3Path = System.getProperty("java.io.tmpdir") + File.separator + "download_" + UUID.randomUUID() + ".mp3";
        System.out.println("⬇ 下载请求，正在从源地址转码音频: " + inputPath);

        boolean success = runFfmpeg(inputPath, outputMp3Path);

        if (!success) return ResponseEntity.internalServerError().build();

        File mp3File = new File(outputMp3Path);
        Resource resource = new FileSystemResource(mp3File);

        String fileName = "audio.mp3";
        if (mediaFile.getFilename() != null) {
            fileName = mediaFile.getFilename().replaceAll("\\.[^.]+$", "") + ".mp3";
        }
        String encodedName = URLEncoder.encode(fileName, StandardCharsets.UTF_8);

        return ResponseEntity.ok()
                .contentType(MediaType.parseMediaType("audio/mpeg"))
                .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename*=UTF-8''" + encodedName)
                .body(resource);
    }

    private boolean runFfmpeg(String inputPath, String outputPath) {
        try {
            List<String> command = new ArrayList<>();
            command.add("ffmpeg");
            command.add("-y");
            command.add("-i");
            command.add(inputPath);
            command.add("-vn");
            command.add("-acodec");
            command.add("libmp3lame");
            command.add("-q:a");
            command.add("2");
            command.add(outputPath);

            ProcessBuilder pb = new ProcessBuilder(command);
            pb.redirectErrorStream(true);
            pb.redirectOutput(ProcessBuilder.Redirect.INHERIT);
            Process process = pb.start();
            return process.waitFor(15, TimeUnit.MINUTES) && process.exitValue() == 0;
        } catch (Exception e) {
            e.printStackTrace();
            return false;
        }
    }

    private void requireOwner(MediaFile mediaFile, Long userId) {
        if (mediaFile == null) throw new BusinessException(ErrorCode.NOT_FOUND, "找不到文件记录");
        if (userId == null || mediaFile.getUserId() == null || !mediaFile.getUserId().equals(userId)) {
            throw new BusinessException(ErrorCode.FORBIDDEN, "无权访问该视频");
        }
    }
}
