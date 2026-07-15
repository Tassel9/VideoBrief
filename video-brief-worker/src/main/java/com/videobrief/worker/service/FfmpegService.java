package com.videobrief.worker.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.worker.domain.MediaModels;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

@Service
@Slf4j
@RequiredArgsConstructor
public class FfmpegService {
    private static final Pattern PTS_TIME = Pattern.compile("pts_time:([0-9]+(?:\\.[0-9]+)?)");
    private final AnalysisProperties properties;
    private final ObjectMapper objectMapper;

    public MediaModels.MediaMetadata probe(Path videoPath) {
        CommandResult result = run(List.of(properties.getFfprobePath(), "-v", "error",
                "-show_entries", "format=duration:stream=codec_type,width,height",
                "-of", "json", videoPath.toString()), Duration.ofMinutes(2));
        try {
            JsonNode root = objectMapper.readTree(result.output());
            double seconds = root.path("format").path("duration").asDouble(0);
            boolean hasAudio = false;
            boolean hasVideo = false;
            Integer width = null;
            Integer height = null;
            for (JsonNode stream : root.path("streams")) {
                String type = stream.path("codec_type").asText();
                hasAudio |= "audio".equals(type);
                if ("video".equals(type)) {
                    hasVideo = true;
                    width = stream.path("width").isNumber() ? stream.path("width").asInt() : null;
                    height = stream.path("height").isNumber() ? stream.path("height").asInt() : null;
                }
            }
            return new MediaModels.MediaMetadata(Math.max(0, Math.round(seconds * 1000)),
                    hasAudio, hasVideo, width, height);
        } catch (Exception e) {
            throw new MediaProcessingException("FFprobe output is invalid", e);
        }
    }

    public List<MediaModels.AudioSlice> extractAudioSlices(Path videoPath, Path outputDir,
                                                            MediaModels.MediaMetadata metadata) {
        if (!metadata.hasAudio()) return List.of();
        try { Files.createDirectories(outputDir); }
        catch (IOException e) { throw new MediaProcessingException("Cannot create audio directory", e); }
        String pattern = outputDir.resolve("audio-%04d.wav").toString();
        run(List.of(properties.getFfmpegPath(), "-y", "-i", videoPath.toString(),
                "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
                "-f", "segment", "-segment_time", String.valueOf(properties.getAudioSegmentSeconds()),
                "-reset_timestamps", "1", pattern), Duration.ofMinutes(30));
        try {
            List<Path> files = Files.list(outputDir).filter(p -> p.getFileName().toString().endsWith(".wav"))
                    .sorted().toList();
            List<MediaModels.AudioSlice> slices = new ArrayList<>();
            long length = properties.getAudioSegmentSeconds() * 1000L;
            for (int i = 0; i < files.size(); i++) {
                long start = i * length;
                slices.add(new MediaModels.AudioSlice(i, start,
                        Math.min(metadata.durationMs(), start + length), files.get(i)));
            }
            return slices;
        } catch (IOException e) {
            throw new MediaProcessingException("Cannot list audio slices", e);
        }
    }

    public List<MediaModels.KeyFrame> extractKeyFrames(Path videoPath, Path outputDir,
                                                       MediaModels.MediaMetadata metadata) {
        if (!metadata.hasVideo()) return List.of();
        try { Files.createDirectories(outputDir); }
        catch (IOException e) { throw new MediaProcessingException("Cannot create frame directory", e); }
        String threshold = String.format(Locale.ROOT, "%.2f", properties.getSceneThreshold());
        String min = String.valueOf(properties.getMinimumFrameIntervalSeconds());
        String fallback = String.valueOf(properties.getFallbackFrameIntervalSeconds());
        String filter = "select=if(eq(n\\,0)\\,1\\,if(gte(t-prev_selected_t\\," + fallback
                + ")\\,1\\,if(gte(t-prev_selected_t\\," + min + ")\\,gt(scene\\," + threshold
                + ")\\,0)))" + ",showinfo";
        CommandResult result = run(List.of(properties.getFfmpegPath(), "-y", "-i", videoPath.toString(),
                "-vf", filter, "-fps_mode", "vfr", "-frames:v", String.valueOf(properties.getMaxKeyframes()),
                "-q:v", "2", outputDir.resolve("frame-%06d.jpg").toString()), Duration.ofMinutes(30));
        List<Long> timestamps = new ArrayList<>();
        Matcher matcher = PTS_TIME.matcher(result.output());
        while (matcher.find()) timestamps.add(Math.round(Double.parseDouble(matcher.group(1)) * 1000));
        try {
            List<Path> frames = Files.list(outputDir).filter(p -> p.getFileName().toString().endsWith(".jpg"))
                    .sorted(Comparator.comparing(Path::toString)).limit(properties.getMaxKeyframes()).toList();
            List<MediaModels.KeyFrame> resultFrames = new ArrayList<>();
            for (int i = 0; i < frames.size(); i++) {
                long timestamp = i < timestamps.size() ? timestamps.get(i)
                        : Math.min(metadata.durationMs(), i * properties.getFallbackFrameIntervalSeconds() * 1000L);
                resultFrames.add(new MediaModels.KeyFrame(i, timestamp, frames.get(i)));
            }
            return resultFrames;
        } catch (IOException e) {
            throw new MediaProcessingException("Cannot list key frames", e);
        }
    }

    /** Compatibility method for the V1 worker path. */
    public double extractAudio(String videoPath, String outputPath) {
        Path input = Path.of(videoPath);
        MediaModels.MediaMetadata metadata = probe(input);
        run(List.of(properties.getFfmpegPath(), "-y", "-i", input.toString(), "-vn", "-ac", "1",
                "-ar", "16000", outputPath), Duration.ofMinutes(30));
        return metadata.durationMs() / 1000.0;
    }

    public double getAudioDuration(String audioPath) {
        return probe(Path.of(audioPath)).durationMs() / 1000.0;
    }

    private CommandResult run(List<String> command, Duration timeout) {
        log.debug("Running media command: {}", command);
        Process process = null;
        try {
            process = new ProcessBuilder(command).redirectErrorStream(true).start();
            String output = new String(process.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
            if (!process.waitFor(timeout.toMillis(), TimeUnit.MILLISECONDS)) {
                process.destroyForcibly();
                throw new MediaProcessingException("Media command timed out");
            }
            if (process.exitValue() != 0) {
                throw new MediaProcessingException("Media command failed: " + tail(output, 2000));
            }
            return new CommandResult(process.exitValue(), output);
        } catch (IOException e) {
            throw new MediaProcessingException("Cannot start FFmpeg/FFprobe. Check configured binary path", e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            if (process != null) process.destroyForcibly();
            throw new MediaProcessingException("Media command interrupted", e);
        }
    }

    private String tail(String value, int max) {
        return value.length() <= max ? value : value.substring(value.length() - max);
    }

    private record CommandResult(int exitCode, String output) {}

    public static class MediaProcessingException extends RuntimeException {
        public MediaProcessingException(String message) { super(message); }
        public MediaProcessingException(String message, Throwable cause) { super(message, cause); }
    }
}
