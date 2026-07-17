package com.videobrief.service.config;

import com.videobrief.common.exception.BizException;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

@Component
@RequiredArgsConstructor
public class VideoMediaValidator {
    private static final int OUTPUT_LIMIT = 1024 * 1024;
    private final UploadStorageProperties properties;

    public void validate(Path mediaFile) {
        List<String> command = List.of(properties.getFfprobePath(), "-v", "error",
                "-select_streams", "v:0", "-show_entries", "stream=codec_type",
                "-of", "default=noprint_wrappers=1:nokey=1", mediaFile.toString());
        Process process = null;
        try {
            process = start(command);
            Process running = process;
            CompletableFuture<String> stdout = CompletableFuture.supplyAsync(
                    () -> readBounded(running.getInputStream()));
            CompletableFuture<String> stderr = CompletableFuture.supplyAsync(
                    () -> readBounded(running.getErrorStream()));
            if (!process.waitFor(properties.getFfprobeTimeoutSeconds(), TimeUnit.SECONDS)) {
                process.destroyForcibly();
                throw new BizException("视频媒体校验超时");
            }
            String output = stdout.get(5, TimeUnit.SECONDS).trim();
            String error = stderr.get(5, TimeUnit.SECONDS).trim();
            if (process.exitValue() != 0 || !"video".equalsIgnoreCase(output)) {
                throw new BizException("文件不包含可识别的视频轨" + (error.isBlank() ? "" : ": " + truncate(error)));
            }
        } catch (BizException e) {
            throw e;
        } catch (Exception e) {
            if (process != null) process.destroyForcibly();
            throw new BizException("FFprobe 不可用或媒体校验失败");
        }
    }

    Process start(List<String> command) throws Exception {
        return new ProcessBuilder(command).start();
    }

    private String readBounded(InputStream input) {
        try (input) {
            byte[] buffer = new byte[8192];
            byte[] collected = new byte[OUTPUT_LIMIT];
            int offset = 0;
            int read;
            while ((read = input.read(buffer)) >= 0) {
                int copy = Math.min(read, OUTPUT_LIMIT - offset);
                if (copy > 0) {
                    System.arraycopy(buffer, 0, collected, offset, copy);
                    offset += copy;
                }
            }
            return new String(collected, 0, offset, StandardCharsets.UTF_8);
        } catch (Exception e) {
            return "";
        }
    }

    private String truncate(String value) {
        return value.substring(0, Math.min(300, value.length()));
    }
}
