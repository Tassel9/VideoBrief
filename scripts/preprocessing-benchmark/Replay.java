import com.example.server.config.ThreadPoolConfig;
import com.example.server.dto.VideoContext;
import com.example.server.service.*;
import com.example.server.utils.*;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;

import java.io.File;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;

public class Replay {
    static final Path ROOT = Path.of("/bench");
    static final ObjectMapper JSON = new ObjectMapper();
    static final String[] VIDEOS = {"static", "slides", "cuts", "counter"};
    static final String[] MODES = {"fixed_serial", "scene_serial", "hash_serial", "hash_parallel"};
    static final AgentTelemetry TELEMETRY = new AgentTelemetry(null, null);
    static final MinioUtils STORE = new MinioUtils(null, "fixture", "http://local") {
        @Override public String readableSource(String source) { return source; }
        @Override public String uploadLocalFile(File file, String name, String prefix) {
            return prefix + "/" + name;
        }
    };

    static class BranchTimer extends ThreadPoolTaskExecutor {
        final ThreadPoolTaskExecutor executor;
        final boolean serial;
        volatile long start;
        volatile long end;

        BranchTimer(ThreadPoolTaskExecutor executor, boolean serial) {
            this.executor = executor;
            this.serial = serial;
        }

        @Override public <T> Future<T> submit(Callable<T> work) {
            Future<T> future = executor.submit(() -> {
                start = System.nanoTime();
                try {
                    return work.call();
                } finally {
                    end = System.nanoTime();
                }
            });
            if (serial) {
                try {
                    future.get(120, TimeUnit.SECONDS);
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            }
            return future;
        }
    }

    static double seconds(long nanos) { return nanos / 1e9; }

    static void run(int round, String mode, String video, AliyunAsrUtils asr,
                    ThreadPoolTaskExecutor a, ThreadPoolTaskExecutor o) throws Exception {
        BranchTimer audio = new BranchTimer(a, !mode.equals("hash_parallel"));
        BranchTimer visual = new BranchTimer(o, false);
        var transcription = new SegmentedTranscriptionService(asr, TELEMETRY);
        var ocr = new OcrUtils("/bench/ocr-time");
        String source = "/bench/inputs/" + video + ".mp4";
        Path cpuLog = Path.of("/tmp/bench-ocr-cpu.tsv");
        Files.writeString(cpuLog, "");
        VideoContext context;
        long start, end;
        if (mode.startsWith("hash_")) {
            var service = new VideoContextService(transcription, ocr, STORE, audio, visual, TELEMETRY, 600, 120);
            start = System.nanoTime();
            context = service.build(source, "preprocess bench");
            end = System.nanoTime();
        } else {
            System.setProperty("bench.periodic", Boolean.toString(mode.equals("fixed_serial")));
            var service = new ControlVideoContextService(transcription, ocr, STORE, audio, visual, TELEMETRY, 600, 120);
            start = System.nanoTime();
            context = service.build(source, "preprocess bench");
            end = System.nanoTime();
        }
        var segments = context.segments();
        if (!context.warnings().isEmpty() || segments.size() != 5
                || segments.stream().anyMatch(s -> s.transcript().isBlank())) {
            throw new IllegalStateException("Incomplete evidence: " + context);
        }
        int frames = segments.stream().mapToInt(s -> s.evidenceFrames().size()).sum();
        List<String> cpu = Files.readAllLines(cpuLog);
        if (frames != cpu.size() || frames < 1) throw new IllegalStateException("OCR accounting mismatch");
        double cpuSeconds = cpu.stream().flatMap(line -> Arrays.stream(line.trim().split("\\s+")))
                .mapToDouble(Double::parseDouble).sum();
        Map<String, Object> row = new LinkedHashMap<>();
        row.put("round", round);
        row.put("mode", mode);
        row.put("video", video);
        row.put("wall_s", seconds(end - start));
        row.put("asr_s", seconds(audio.end - audio.start));
        row.put("ocr_branch_s", seconds(visual.end - visual.start));
        row.put("overlap_s", seconds(Math.max(0, Math.min(audio.end, visual.end) - Math.max(audio.start, visual.start))));
        row.put("ocr_cpu_s", cpuSeconds);
        row.put("ocr_calls", frames);
        row.put("segments", segments);
        Path output = ROOT.resolve(video.equals("ui") ? "ui.jsonl" : "runs.jsonl");
        if (round > 0) Files.writeString(output, JSON.writeValueAsString(row) + "\n",
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
        System.out.printf(Locale.ROOT, "round=%d %s %s wall=%.2fs frames=%d%n", round, video, mode,
                seconds(end - start), frames);
    }

    public static void main(String[] args) throws Exception {
        var asr = new AliyunAsrUtils("local", args[0], "pocketsphinx-en-us");
        var config = new ThreadPoolConfig();
        var a = config.asrExecutor();
        var o = config.ocrExecutor();
        a.initialize();
        o.initialize();
        try {
            if (args.length == 2 && args[1].equals("--ui")) {
                if (Files.exists(ROOT.resolve("ui.jsonl"))) throw new IllegalStateException("UI results already exist");
                run(1, "scene_serial", "ui", asr, a, o);
                run(1, "hash_parallel", "ui", asr, a, o);
                return;
            }
            if (Files.exists(ROOT.resolve("runs.jsonl"))) throw new IllegalStateException("use a fresh results directory");
            run(0, "scene_serial", "static", asr, a, o);
            run(0, "hash_parallel", "slides", asr, a, o);
            for (int round = 0; round < 4; round++) {
                for (int index = 0; index < VIDEOS.length; index++) {
                    int video = (index + round) % VIDEOS.length;
                    for (int rank = 0; rank < MODES.length; rank++) {
                        String mode = MODES[(rank + video + round) % MODES.length];
                        run(round + 1, mode, VIDEOS[video], asr, a, o);
                    }
                }
            }
        } finally {
            a.shutdown();
            o.shutdown();
        }
    }
}

