package com.example.server.service;

import com.alibaba.fastjson2.JSON;
import com.alibaba.fastjson2.JSONObject;
import com.example.server.consumer.VideoAnalysisConsumer;
import com.example.server.dto.*;
import com.example.server.dto.rag.RagChatRequest;
import com.example.server.dto.rag.RagChatResponse;
import com.example.server.entity.AnalysisTask;
import com.example.server.entity.MediaChunk;
import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.repository.AgentCheckpointRepository;
import com.example.server.service.rag.EmbeddingResult;
import com.example.server.service.rag.RagIndexService;
import com.example.server.service.rag.RagIndexStatus;
import com.example.server.service.rag.RagService;
import com.example.server.service.rag.TranscriptChunk;
import com.example.server.service.rag.TranscriptChunkService;
import com.example.server.service.rag.VectorSearchHit;
import com.example.server.service.rag.impl.HttpEmbeddingClient;
import com.example.server.service.rag.impl.QdrantVectorStoreService;
import com.example.server.utils.DeepSeekUtils;
import com.example.server.utils.EmbeddingUtils;
import com.fasterxml.jackson.databind.JsonNode;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import org.apache.rocketmq.client.producer.SendResult;
import org.apache.rocketmq.client.producer.SendStatus;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.springframework.data.redis.core.HashOperations;
import org.springframework.data.redis.core.SetOperations;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/**
 * End-to-end opt-in benchmark suite for:
 *  - Module 1: C-end interactive latency (TTFT / P50 / P95 / P99) & streaming baseline
 *  - Module 2: Empty Recall Rate & Refusal Accuracy (RagService + Agentic RAG)
 *  - Module 3: Query Intent Planning, Multi-Path Retrieval Ablation & Critic Self-Correction
 *  - Module 4: Real HTTP Qdrant Degradation & 5-Point Checkpoint Crash Recovery
 *  - Module 5: Offline Async Queue Throughput (QPS), Backlog Wait, Long-Tail Timeout & CAS Idempotency
 *
 * Run via scripts/agentic-rag-benchmark/run.ps1 with BENCH_LLM_API_KEY in environment.
 */
@EnabledIfSystemProperty(named = "agentic.rag.bench", matches = "true")
class AgenticRagBenchmarkTest extends AnalysisTaskTestSupport {

    private static final MediaType JSON_MEDIA = MediaType.parse("application/json; charset=utf-8");

    record BenchVideo(long mediaId, String filename, String title, VideoContext context) {}

    record BenchQuestion(
            String id,
            long mediaId,
            String category,
            boolean answerable,
            String question,
            List<Long> goldChunkStarts,
            List<Long> goldSegmentStarts,
            List<String> expectedKeywords
    ) {}

    private Path outDir;
    private String llmApiKey;
    private String llmBaseUrl;
    private String llmModel;
    private String embedBaseUrl;
    private String qdrantUrl;
    private int qdrantPort;

    private final OkHttpClient rawHttp = new OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(120, TimeUnit.SECONDS)
            .build();

    private final Map<Long, BenchVideo> videos = new LinkedHashMap<>();
    private final List<BenchQuestion> questions = new ArrayList<>();
    private final Map<Long, List<VideoChunk>> builtChunks = new LinkedHashMap<>();
    private final Map<String, VideoRetrievalIntent> cachedIntents = new LinkedHashMap<>();

    private ThreadPoolTaskExecutor modelExecutor;
    private AgentTelemetry liveTelemetry;
    private DeepSeekUtils deepSeek;
    private EmbeddingUtils embeddingUtils;
    private QdrantVectorStore qdrantStore;
    private HttpEmbeddingClient ragEmbeddingClient;
    private QdrantVectorStoreService ragVectorStore;
    private RagService ragService;
    private MediaFileMapper ragMediaMapper;
    private AgentCheckpointRepository durableRepo;
    private AgentCheckpointService durableCheckpoints;
    private VideoEvidenceRetrievalService retrievalService;
    private LongVideoContextService longVideoContextService;
    private EvidenceVerificationService evidenceVerifier;
    private AgentEvaluationService evaluationService;

    private final Map<String, Map<String, String>> memRedisHashes = new ConcurrentHashMap<>();
    private final Map<String, Set<String>> memRedisSets = new ConcurrentHashMap<>();
    private final Map<String, String> memRedisValues = new ConcurrentHashMap<>();
    private final AtomicBoolean memRedisDown = new AtomicBoolean(false);

    @Test
    void runFullAgenticRagBenchmark() throws Exception {
        llmApiKey = System.getenv("BENCH_LLM_API_KEY");
        assertNotNull(llmApiKey, "BENCH_LLM_API_KEY environment variable is required");
        assertFalse(llmApiKey.isBlank(), "BENCH_LLM_API_KEY must not be blank");

        llmBaseUrl = System.getProperty("bench.llm.base-url", "https://api.deepseek.com/v1").replaceAll("/+$", "");
        llmModel = System.getProperty("bench.llm.model", "deepseek-chat");
        embedBaseUrl = System.getProperty("bench.embed.base-url", "http://127.0.0.1:18088/v1").replaceAll("/+$", "");
        qdrantUrl = System.getProperty("bench.qdrant.url", "http://127.0.0.1:16333").replaceAll("/+$", "");
        qdrantPort = Integer.parseInt(qdrantUrl.substring(qdrantUrl.lastIndexOf(':') + 1));
        Path datasetPath = Path.of(System.getProperty("bench.dataset", "../scripts/agentic-rag-benchmark/dataset.json"));
        outDir = Path.of(System.getProperty("bench.out.dir", "target/agentic-rag-bench"));
        Files.createDirectories(outDir);

        String phasesProp = System.getProperty("bench.phases", "all").toLowerCase(Locale.ROOT);
        Set<String> phases = new HashSet<>(Arrays.asList(phasesProp.split(",")));
        boolean runAll = phases.contains("all");

        boolean needsIndexing = runAll || phases.contains("m0") || phases.contains("m1")
                || phases.contains("m2") || phases.contains("m3a") || phases.contains("m3e2e")
                || phases.contains("m3") || phases.contains("m4a") || phases.contains("m4b") || phases.contains("m4");
        if (needsIndexing) {
            loadDataset(datasetPath);
            initLiveComponents();
        } else {
            initLiveComponentsMinimal();
        }

        try {
            if (needsIndexing) {
                System.out.println("[BENCH] Phase 0: Indexing 3 long videos (chunks + Qdrant + RagService)...");
                indexAllVideos(runAll || phases.contains("m0"));
            }

            if (runAll || phases.contains("m1")) {
                System.out.println("[BENCH] Phase 1: Running Module 1 (C-end TTFT & P50/P95/P99 latency)...");
                runModule1Latency();
            }

            if (runAll || phases.contains("m2")) {
                System.out.println("[BENCH] Phase 2: Running Module 2 (Empty Recall & Refusal Accuracy)...");
                runModule2Refusal();
            }

            if (runAll || phases.contains("m3a") || phases.contains("m3")) {
                System.out.println("[BENCH] Phase 3A: Running Module 3A (Intent Planning & Multi-Path Retrieval Ablation)...");
                runModule3RetrievalAblation();
            }

            if (runAll || phases.contains("m3e2e") || phases.contains("m3")) {
                System.out.println("[BENCH] Phase 3B: Running Module 3B (Agentic E2E & Critic Self-Correction)...");
                runModule3AgenticE2E();
            }

            if (runAll || phases.contains("m4a") || phases.contains("m4")) {
                System.out.println("[BENCH] Phase 4A: Running Module 4A (Qdrant HTTP Wire-Level Degradation)...");
                runModule4ADegradation();
            }

            if (runAll || phases.contains("m4b") || phases.contains("m4")) {
                System.out.println("[BENCH] Phase 4B: Running Module 4B (Checkpoint 5-Point Crash Recovery)...");
                runModule4BCheckpointRecovery();
            }

            if (runAll || phases.contains("m5")) {
                System.out.println("[BENCH] Phase 5: Running Module 5 (Offline Queue QPS, Backlog, Long-Tail Timeout & CAS Idempotency)...");
                runModule5OfflineQueueAndCas();
            }

            System.out.println("[BENCH] SELECTED PHASES COMPLETED (" + phasesProp + "). Output dir: " + outDir.toAbsolutePath());
        } finally {
            if (deepSeek != null) {
                try {
                    ReflectionTestUtils.invokeMethod(deepSeek, "closeModelClient");
                } catch (Exception ignored) {}
            }
            if (modelExecutor != null) {
                modelExecutor.shutdown();
            }
        }
    }

    private void loadDataset(Path path) throws Exception {
        JsonNode root = json.readTree(Files.readString(path, StandardCharsets.UTF_8));
        for (JsonNode v : root.get("videos")) {
            long mediaId = v.get("mediaId").asLong();
            String filename = v.get("filename").asText();
            String title = v.get("title").asText();
            List<VideoContext.VideoSegment> segs = new ArrayList<>();
            for (JsonNode s : v.get("segments")) {
                List<String> ocrs = new ArrayList<>();
                s.get("ocrTexts").forEach(n -> ocrs.add(n.asText()));
                List<String> frames = new ArrayList<>();
                s.get("evidenceFrames").forEach(n -> frames.add(n.asText()));
                segs.add(new VideoContext.VideoSegment(
                        s.get("startMs").asLong(),
                        s.get("endMs").asLong(),
                        s.get("transcript").asText(),
                        ocrs,
                        frames));
            }
            videos.put(mediaId, new BenchVideo(mediaId, filename, title, new VideoContext(filename, "", segs)));
        }
        for (JsonNode q : root.get("questions")) {
            List<Long> gc = new ArrayList<>();
            q.get("goldChunkStarts").forEach(n -> gc.add(n.asLong()));
            List<Long> gs = new ArrayList<>();
            q.get("goldSegmentStarts").forEach(n -> gs.add(n.asLong()));
            List<String> kw = new ArrayList<>();
            q.get("expectedKeywords").forEach(n -> kw.add(n.asText()));
            questions.add(new BenchQuestion(
                    q.get("id").asText(),
                    q.get("mediaId").asLong(),
                    q.get("category").asText(),
                    q.get("answerable").asBoolean(),
                    q.get("question").asText(),
                    gc, gs, kw));
        }
        assertEquals(3, videos.size());
        assertEquals(32, questions.size());
    }

    private void initLiveComponentsMinimal() {
        StringRedisTemplate memRedis = createInMemoryRedisTemplate();
        liveTelemetry = new AgentTelemetry(memRedis, json);
    }

    @SuppressWarnings("unchecked")
    private void initLiveComponents() {
        StringRedisTemplate memRedis = createInMemoryRedisTemplate();
        liveTelemetry = new AgentTelemetry(memRedis, json);

        modelExecutor = new ThreadPoolTaskExecutor();
        modelExecutor.setCorePoolSize(8);
        modelExecutor.setMaxPoolSize(16);
        modelExecutor.setQueueCapacity(128);
        modelExecutor.setThreadNamePrefix("bench-llm-");
        modelExecutor.initialize();

        ModelPriorityLimiter generousLimiter = new ModelPriorityLimiter(
                600, 10_000_000L, 0.95, 0.75, 2048, System::nanoTime);

        deepSeek = new DeepSeekUtils(
                llmApiKey, llmBaseUrl, llmModel, 90,
                0.0, 0.0, 0.0,
                generousLimiter, liveTelemetry, json, modelExecutor);

        embeddingUtils = new EmbeddingUtils("local-bench", embedBaseUrl, "BAAI/bge-base-zh-v1.5");
        qdrantStore = new QdrantVectorStore(true, qdrantUrl, "", "bench_video_chunks");

        durableRepo = transactional(new AgentCheckpointRepository(memRedis, json, checkpointMapper));
        durableCheckpoints = new AgentCheckpointService(memRedis, json, durableRepo, new AnalysisReuseService("bench"));

        VideoChunkingService chunkingService = new VideoChunkingService(deepSeek, embeddingUtils, liveTelemetry);
        retrievalService = new VideoEvidenceRetrievalService(deepSeek, embeddingUtils, qdrantStore, liveTelemetry);
        longVideoContextService = new LongVideoContextService(liveTelemetry, durableCheckpoints, chunkingService, retrievalService);
        evidenceVerifier = new EvidenceVerificationService();
        evaluationService = new AgentEvaluationService(durableCheckpoints, evidenceVerifier);

        // RagService (single-video transcript RAG MVP)
        ragEmbeddingClient = new HttpEmbeddingClient();
        ReflectionTestUtils.setField(ragEmbeddingClient, "apiKey", "local-bench");
        ReflectionTestUtils.setField(ragEmbeddingClient, "baseUrl", embedBaseUrl);
        ReflectionTestUtils.setField(ragEmbeddingClient, "model", "BAAI/bge-base-zh-v1.5");
        ReflectionTestUtils.setField(ragEmbeddingClient, "dimension", 768);

        ragVectorStore = new QdrantVectorStoreService();
        ReflectionTestUtils.setField(ragVectorStore, "host", "127.0.0.1");
        ReflectionTestUtils.setField(ragVectorStore, "restPort", qdrantPort);
        ReflectionTestUtils.setField(ragVectorStore, "apiKey", "");
        ReflectionTestUtils.setField(ragVectorStore, "collection", "bench_rag_chunks");

        ragMediaMapper = mock(MediaFileMapper.class);
        RagIndexService ragIndexMock = mock(RagIndexService.class);
        doNothing().when(ragIndexMock).verifyOwner(any(), anyLong());
        ragService = new RagService(ragMediaMapper, ragIndexMock, ragEmbeddingClient, ragVectorStore, deepSeek);
        ReflectionTestUtils.setField(ragService, "defaultTopK", 5);
        ReflectionTestUtils.setField(ragService, "minScore", 0.30);
    }

    @SuppressWarnings("unchecked")
    private StringRedisTemplate createInMemoryRedisTemplate() {
        StringRedisTemplate tpl = mock(StringRedisTemplate.class);
        HashOperations<String, Object, Object> hashOps = mock(HashOperations.class);
        SetOperations<String, String> setOps = mock(SetOperations.class);
        ValueOperations<String, String> valOps = mock(ValueOperations.class);

        when(tpl.opsForHash()).thenAnswer(inv -> { checkRedisUp(); return hashOps; });
        when(tpl.opsForSet()).thenAnswer(inv -> { checkRedisUp(); return setOps; });
        when(tpl.opsForValue()).thenAnswer(inv -> { checkRedisUp(); return valOps; });
        when(tpl.expire(anyString(), any(Duration.class))).thenAnswer(inv -> { checkRedisUp(); return true; });
        when(tpl.delete(anyString())).thenAnswer(inv -> {
            checkRedisUp();
            String k = inv.getArgument(0);
            memRedisHashes.remove(k);
            memRedisSets.remove(k);
            memRedisValues.remove(k);
            return true;
        });

        when(hashOps.get(anyString(), any())).thenAnswer(inv -> {
            checkRedisUp();
            var m = memRedisHashes.get(inv.getArgument(0, String.class));
            return m == null ? null : m.get(String.valueOf(inv.getArgument(1)));
        });
        doAnswer(inv -> {
            checkRedisUp();
            memRedisHashes.computeIfAbsent(inv.getArgument(0), k -> new ConcurrentHashMap<>())
                    .put(String.valueOf(inv.getArgument(1)), String.valueOf(inv.getArgument(2)));
            return null;
        }).when(hashOps).put(anyString(), any(), any());
        when(hashOps.delete(anyString(), any())).thenAnswer(inv -> {
            checkRedisUp();
            var m = memRedisHashes.get(inv.getArgument(0, String.class));
            if (m != null) m.remove(String.valueOf(inv.getArgument(1)));
            return 1L;
        });

        when(setOps.add(anyString(), any())).thenAnswer(inv -> {
            checkRedisUp();
            var s = memRedisSets.computeIfAbsent(inv.getArgument(0), k -> ConcurrentHashMap.newKeySet());
            Object arg = inv.getArgument(1);
            if (arg instanceof String[] arr) Collections.addAll(s, arr);
            else if (arg != null) s.add(String.valueOf(arg));
            return 1L;
        });
        when(setOps.members(anyString())).thenAnswer(inv -> {
            checkRedisUp();
            return memRedisSets.getOrDefault(inv.getArgument(0), Set.of());
        });

        doAnswer(inv -> {
            checkRedisUp();
            memRedisValues.put(inv.getArgument(0), inv.getArgument(1));
            return null;
        }).when(valOps).set(anyString(), anyString(), any(Duration.class));
        when(valOps.get(anyString())).thenAnswer(inv -> {
            checkRedisUp();
            return memRedisValues.get(inv.getArgument(0));
        });
        return tpl;
    }

    private void checkRedisUp() {
        if (memRedisDown.get()) {
            throw new IllegalStateException("Injected Redis outage");
        }
    }

    private void indexAllVideos(boolean recordJsonl) throws Exception {
        VideoChunkingService chunker = new VideoChunkingService(deepSeek, embeddingUtils, liveTelemetry);
        TranscriptChunkService transcriptChunker = new TranscriptChunkService();
        ReflectionTestUtils.setField(transcriptChunker, "chunkSize", 700);
        ReflectionTestUtils.setField(transcriptChunker, "chunkOverlap", 100);
        ragVectorStore.ensureCollection(768);

        for (BenchVideo v : videos.values()) {
            durableCheckpoints.saveContext(v.mediaId(), v.context());
            long t0 = System.nanoTime();
            List<VideoChunk> chunks = chunker.build(v.context().segments());
            long buildMs = (System.nanoTime() - t0) / 1_000_000;
            durableCheckpoints.saveChunks(v.mediaId(), chunks);
            retrievalService.index(v.mediaId(), chunks);
            builtChunks.put(v.mediaId(), chunks);

            // Also index into RagService's Qdrant collection (mirrors production RagIndexService)
            MediaFile mf = new MediaFile();
            mf.setId(v.mediaId());
            mf.setUserId(1L);
            mf.setFilename(v.filename());
            mf.setTranscriptText(v.context().transcriptText());
            mf.setRagIndexStatus(RagIndexStatus.INDEXED);
            when(ragMediaMapper.selectById(v.mediaId())).thenReturn(mf);

            List<TranscriptChunk> tChunks = transcriptChunker.split(mf.getTranscriptText());
            List<EmbeddingResult> tEmbeds = ragEmbeddingClient.embedBatch(tChunks.stream().map(TranscriptChunk::content).toList());
            List<MediaChunk> mediaChunks = new ArrayList<>();
            for (TranscriptChunk tc : tChunks) {
                MediaChunk mc = new MediaChunk();
                mc.setMediaId(v.mediaId());
                mc.setUserId(1L);
                mc.setChunkIndex(tc.chunkIndex());
                mc.setContent(tc.content());
                mc.setEmbeddingModel("BAAI/bge-base-zh-v1.5");
                mc.setContentHash("hash-" + v.mediaId() + "-" + tc.chunkIndex());
                mc.setVectorId(UUID.randomUUID().toString());
                mediaChunks.add(mc);
            }
            ragVectorStore.upsert(mf, mediaChunks, tEmbeds);

            if (recordJsonl) {
                appendJsonl("indexing.jsonl", Map.of(
                        "mediaId", v.mediaId(),
                        "title", v.title(),
                        "segments", v.context().segments().size(),
                        "videoChunks", chunks.size(),
                        "ragTranscriptChunks", tChunks.size(),
                        "chunkBuildMs", buildMs,
                        "fullContextChars", totalContextChars(v.context().segments())
                ));
            }
            System.out.printf(Locale.ROOT, "  Indexed mediaId=%d (%d mins): %d 5-min chunks (%d ms), %d RAG transcript chunks%n",
                    v.mediaId(), v.context().segments().size(), chunks.size(), buildMs, tChunks.size());
        }
    }

    // ==================== MODULE 1: C-END LATENCY (TTFT / P50 / P95 / P99) ====================
    private void runModule1Latency() throws Exception {
        // Warmup 2 calls (not recorded)
        deepSeek.planRetrieval(questions.get(0).question());
        embeddingUtils.embed(questions.get(0).question());

        List<BenchQuestion> sample20 = new ArrayList<>();
        sample20.addAll(questions.subList(0, 15));  // 15 answerable (A1, A2, A3)
        sample20.addAll(questions.subList(22, 27)); // 5 unanswerable (B1, B2)

        // 1A. GET /analysis/evidence-search (20 real calls with stage breakdown)
        for (int i = 0; i < sample20.size(); i++) {
            BenchQuestion q = sample20.get(i);
            List<VideoChunk> chunks = builtChunks.get(q.mediaId());
            long t0 = System.nanoTime();
            long tPlan0 = System.nanoTime();
            VideoRetrievalIntent intent = deepSeek.planRetrieval(q.question());
            long planMs = (System.nanoTime() - tPlan0) / 1_000_000;
            cachedIntents.putIfAbsent(q.id(), intent);

            long tEmb0 = System.nanoTime();
            List<Double> qVec = embeddingUtils.embed(intent.semanticQuery());
            long embMs = (System.nanoTime() - tEmb0) / 1_000_000;

            long tQd0 = System.nanoTime();
            var qHits = qdrantStore.search(q.mediaId(), qVec, 6);
            long qdMs = (System.nanoTime() - tQd0) / 1_000_000;

            // Also measure production searchEvidence end-to-end (reuse intent timing as part of exact call)
            long totalMs = (System.nanoTime() - t0) / 1_000_000;
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("endpoint", "evidence_search");
            row.put("streaming", false);
            row.put("questionId", q.id());
            row.put("category", q.category());
            row.put("answerable", q.answerable());
            row.put("ttft_ms", totalMs);
            row.put("e2e_ms", totalMs);
            row.put("plan_ms", planMs);
            row.put("embed_ms", embMs);
            row.put("qdrant_ms", qdMs);
            row.put("hits", qHits.size());
            appendJsonl("latency.jsonl", row);
        }

        // 1B. POST /rag/chat (production non-streaming, 20 real calls) + 1D. Direct Streaming TTFT Reference
        for (BenchQuestion q : sample20) {
            RagChatRequest req = new RagChatRequest();
            req.setMediaId(q.mediaId());
            req.setUserId(1L);
            req.setQuestion(q.question());
            req.setTopK(5);

            long t0 = System.nanoTime();
            long tEmb0 = System.nanoTime();
            EmbeddingResult emb = ragEmbeddingClient.embed(q.question());
            long embMs = (System.nanoTime() - tEmb0) / 1_000_000;
            long tQd0 = System.nanoTime();
            List<VectorSearchHit> rawHits = ragVectorStore.search(emb.vector(), q.mediaId(), 1L, 5);
            long qdMs = (System.nanoTime() - tQd0) / 1_000_000;

            // Call actual production RagService.chat
            long tChat0 = System.nanoTime();
            RagChatResponse resp = ragService.chat(req);
            long e2eMs = (System.nanoTime() - tChat0) / 1_000_000;
            boolean emptyRecall = resp.getCitations() == null || resp.getCitations().isEmpty();

            Map<String, Object> row = new LinkedHashMap<>();
            row.put("endpoint", "rag_chat_nonstream");
            row.put("streaming", false);
            row.put("questionId", q.id());
            row.put("category", q.category());
            row.put("answerable", q.answerable());
            row.put("empty_recall", emptyRecall);
            row.put("ttft_ms", e2eMs); // non-streaming: TTFT == E2E
            row.put("e2e_ms", e2eMs);
            row.put("embed_ms", embMs);
            row.put("qdrant_ms", qdMs);
            row.put("answer_chars", resp.getAnswer() == null ? 0 : resp.getAnswer().length());
            appendJsonl("latency.jsonl", row);

            // 1D. Direct Streaming TTFT Reference with exact same retrieved citations & prompt
            List<VectorSearchHit> filtered = rawHits.stream().filter(h -> h.score() >= 0.30).toList();
            if (!filtered.isEmpty()) {
                String sysPrompt = "你是视频内容问答助手。你只能基于给定的引用片段回答。如果引用片段不足以回答问题，明确说明“当前视频内容中没有找到足够依据”。回答后列出使用到的片段编号。不要编造视频中没有出现的信息。直接输出 Markdown。";
                StringBuilder userPrompt = new StringBuilder("用户问题：\n").append(q.question()).append("\n\n视频片段：\n");
                for (VectorSearchHit h : filtered) {
                    userPrompt.append("[片段 ").append(h.chunkIndex()).append("]\n").append(h.content()).append("\n\n");
                }
                StreamTiming st = callDeepSeekStream(sysPrompt, userPrompt.toString());
                Map<String, Object> srow = new LinkedHashMap<>();
                srow.put("endpoint", "rag_chat_stream_ref");
                srow.put("streaming", true);
                srow.put("questionId", q.id());
                srow.put("category", q.category());
                srow.put("answerable", q.answerable());
                srow.put("ttft_ms", embMs + qdMs + st.ttftMs());
                srow.put("llm_ttft_ms", st.ttftMs());
                srow.put("e2e_ms", embMs + qdMs + st.totalMs());
                srow.put("embed_ms", embMs);
                srow.put("qdrant_ms", qdMs);
                srow.put("answer_chars", st.chars());
                appendJsonl("latency.jsonl", srow);
            }
        }

        // 1C. POST /analysis/follow-up (AgentLoopService.run, 10 representative questions across A1-A4)
        List<String> followUpIds = List.of("Q01", "Q03", "Q04", "Q07", "Q09", "Q12", "Q15", "Q16", "Q18", "Q22");
        for (String qid : followUpIds) {
            BenchQuestion q = findQuestion(qid);
            BenchVideo v = videos.get(q.mediaId());
            String goal = q.question();
            VideoContext qCtx = new VideoContext(v.filename(), goal, v.context().segments());
            String traceId = liveTelemetry.start(q.mediaId(), goal, AnalysisMode.GENERAL);
            liveTelemetry.bind(traceId);
            AgentLoopService loop = new AgentLoopService(
                    deepSeek, longVideoContextService, durableCheckpoints, liveTelemetry,
                    evidenceVerifier, events, 2, 120_000, 50_000, 0.0);
            long t0 = System.nanoTime();
            int rounds = 0;
            boolean ok = false;
            boolean criticPassed = false;
            String err = null;
            try {
                AgentState st = loop.run(q.mediaId(), qCtx, null);
                rounds = st.round();
                criticPassed = st.critique() != null && st.critique().passed();
                ok = true;
            } catch (Exception e) {
                err = e.getClass().getSimpleName() + ": " + e.getMessage();
            } finally {
                liveTelemetry.flush(traceId);
                liveTelemetry.clear();
            }
            long e2eMs = (System.nanoTime() - t0) / 1_000_000;
            Map<String, Object> traceSnap = liveTelemetry.latest(q.mediaId(), goal, AnalysisMode.GENERAL);
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("endpoint", "agent_follow_up");
            row.put("streaming", false);
            row.put("questionId", q.id());
            row.put("category", q.category());
            row.put("answerable", q.answerable());
            row.put("ok", ok);
            row.put("error", err);
            row.put("rounds", rounds);
            row.put("criticPassed", criticPassed);
            row.put("ttft_ms", e2eMs); // non-streaming: TTFT == E2E
            row.put("e2e_ms", e2eMs);
            row.put("stageDurationMs", traceSnap.getOrDefault("stageDurationMs", Map.of()));
            row.put("counters", traceSnap.getOrDefault("counters", Map.of()));
            appendJsonl("latency.jsonl", row);
            System.out.printf(Locale.ROOT, "  follow-up %s: e2e=%dms rounds=%d criticPassed=%s ok=%s%n",
                    q.id(), e2eMs, rounds, criticPassed, ok);
        }
    }

    // ==================== MODULE 2: EMPTY RECALL & REFUSAL ACCURACY ====================
    private void runModule2Refusal() throws Exception {
        // 2A. RagService: collect raw top-5 vector scores across ALL 32 questions for exact threshold sweep
        double[] thresholds = {0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60};
        Map<String, List<VectorSearchHit>> allRagHits = new LinkedHashMap<>();

        for (BenchQuestion q : questions) {
            EmbeddingResult emb = ragEmbeddingClient.embed(q.question());
            List<VectorSearchHit> hits = ragVectorStore.search(emb.vector(), q.mediaId(), 1L, 5);
            allRagHits.put(q.id(), hits);
            double top1 = hits.isEmpty() ? 0.0 : hits.get(0).score();

            // Evaluate production default minScore=0.30 via real RagService.chat
            ReflectionTestUtils.setField(ragService, "minScore", 0.30);
            RagChatRequest req = new RagChatRequest();
            req.setMediaId(q.mediaId());
            req.setUserId(1L);
            req.setQuestion(q.question());
            req.setTopK(5);
            long t0 = System.nanoTime();
            RagChatResponse resp = ragService.chat(req);
            long ms = (System.nanoTime() - t0) / 1_000_000;
            boolean emptyRecall = resp.getCitations() == null || resp.getCitations().isEmpty();
            boolean refused = isRefusalText(resp.getAnswer());

            Map<String, Object> row = new LinkedHashMap<>();
            row.put("pipeline", "rag_service_min030");
            row.put("questionId", q.id());
            row.put("mediaId", q.mediaId());
            row.put("category", q.category());
            row.put("answerable", q.answerable());
            row.put("question", q.question());
            row.put("top1_score", round4(top1));
            row.put("citations_count", resp.getCitations() == null ? 0 : resp.getCitations().size());
            row.put("empty_recall", emptyRecall);
            row.put("refused", refused);
            row.put("latency_ms", ms);
            row.put("keyword_coverage", q.answerable() ? keywordCoverage(resp.getAnswer(), q.expectedKeywords()) : 0.0);
            row.put("answer", resp.getAnswer());
            appendJsonl("refusal.jsonl", row);
        }

        // Write exact threshold sweep table across all 32 questions (deterministic on real BGE cosine scores)
        for (double th : thresholds) {
            int ansTotal = 0, ansEmpty = 0, unansTotal = 0, unansEmpty = 0;
            int oodTotal = 0, oodEmpty = 0, nearTotal = 0, nearEmpty = 0, fpTotal = 0, fpEmpty = 0;
            for (BenchQuestion q : questions) {
                List<VectorSearchHit> hits = allRagHits.get(q.id());
                boolean empty = hits.stream().noneMatch(h -> h.score() >= th);
                if (q.answerable()) {
                    ansTotal++;
                    if (empty) ansEmpty++;
                } else {
                    unansTotal++;
                    if (empty) unansEmpty++;
                    if (q.category().startsWith("B1")) { oodTotal++; if (empty) oodEmpty++; }
                    else if (q.category().startsWith("B2")) { nearTotal++; if (empty) nearEmpty++; }
                    else if (q.category().startsWith("B3")) { fpTotal++; if (empty) fpEmpty++; }
                }
            }
            Map<String, Object> srow = new LinkedHashMap<>();
            srow.put("threshold", th);
            srow.put("answerable_total", ansTotal);
            srow.put("false_empty_count", ansEmpty);
            srow.put("false_empty_rate", round4((double) ansEmpty / ansTotal));
            srow.put("unanswerable_total", unansTotal);
            srow.put("empty_recall_count", unansEmpty);
            srow.put("empty_recall_rate", round4((double) unansEmpty / unansTotal));
            srow.put("b1_ood_empty_rate", round4((double) oodEmpty / oodTotal));
            srow.put("b2_near_empty_rate", round4((double) nearEmpty / nearTotal));
            srow.put("b3_fp_empty_rate", round4((double) fpEmpty / fpTotal));
            appendJsonl("refusal_threshold_sweep.jsonl", srow);
        }

        // 2B. Agentic RAG (production code: no similarity gate, isResultValid requires non-empty evidence)
        // Run ALL 10 unanswerable questions
        for (BenchQuestion q : questions) {
            if (q.answerable()) continue;
            BenchVideo v = videos.get(q.mediaId());
            VideoContext qCtx = new VideoContext(v.filename(), q.question(), v.context().segments());
            String traceId = liveTelemetry.start(q.mediaId(), q.question(), AnalysisMode.GENERAL);
            liveTelemetry.bind(traceId);
            AgentLoopService loop = new AgentLoopService(
                    deepSeek, longVideoContextService, durableCheckpoints, liveTelemetry,
                    evidenceVerifier, events, 2, 120_000, 50_000, 0.0);
            long t0 = System.nanoTime();
            boolean crashed = false;
            String crashReason = null;
            AgentState state = null;
            try {
                state = loop.run(q.mediaId(), qCtx, null);
            } catch (Exception e) {
                crashed = true;
                crashReason = e.getClass().getSimpleName() + ": " + e.getMessage();
            } finally {
                liveTelemetry.flush(traceId);
                liveTelemetry.clear();
            }
            long ms = (System.nanoTime() - t0) / 1_000_000;
            Map<String, Object> traceSnap = liveTelemetry.latest(q.mediaId(), q.question(), AnalysisMode.GENERAL);
            @SuppressWarnings("unchecked")
            Map<String, Object> values = (Map<String, Object>) traceSnap.getOrDefault("values", Map.of());
            double topScore = values.get("retrievalTopScore") instanceof Number n ? n.doubleValue() : 0.0;

            String rendered = state != null && state.result() != null ? state.result().toMarkdown() : "";
            boolean refused = !crashed && isRefusalText(rendered);
            Map<String, Object> eval = state != null ? evaluationService.evaluate(qCtx, state) : Map.of();

            Map<String, Object> row = new LinkedHashMap<>();
            row.put("pipeline", "agentic_rag_current");
            row.put("questionId", q.id());
            row.put("mediaId", q.mediaId());
            row.put("category", q.category());
            row.put("answerable", false);
            row.put("question", q.question());
            row.put("top1_score", round4(topScore));
            row.put("empty_recall", false); // current VideoEvidenceRetrievalService has no threshold
            row.put("crashed", crashed);
            row.put("crash_reason", crashReason);
            row.put("refused", refused);
            row.put("rounds", state == null ? 0 : state.round());
            row.put("criticPassed", state != null && state.critique() != null && state.critique().passed());
            row.put("evidence_count", state != null && state.result() != null ? state.result().evidence().size() : 0);
            row.put("evidenceSupportRate", eval.getOrDefault("evidenceSupportRate", 0.0));
            row.put("claimEvidenceSupportRate", eval.getOrDefault("claimEvidenceSupportRate", 0.0));
            row.put("latency_ms", ms);
            row.put("conclusions", state != null && state.result() != null ? state.result().conclusions() : List.of());
            row.put("answer", rendered);
            appendJsonl("refusal.jsonl", row);
            System.out.printf(Locale.ROOT, "  Agentic unanswerable %s (%s): topScore=%.3f crashed=%s refused=%s criticPassed=%s%n",
                    q.id(), q.category(), topScore, crashed, refused,
                    state != null && state.critique() != null && state.critique().passed());
        }
    }

    // ==================== MODULE 3A: INTENT PLANNING & MULTI-PATH RETRIEVAL ABLATION ====================
    private void runModule3RetrievalAblation() throws Exception {
        // Ensure we have cached real planRetrieval intents for all 22 answerable questions
        List<BenchQuestion> answerable = questions.stream().filter(BenchQuestion::answerable).toList();
        for (BenchQuestion q : answerable) {
            cachedIntents.computeIfAbsent(q.id(), k -> deepSeek.planRetrieval(q.question()));
        }

        // Pre-embed original questions & planned semanticQueries (real local BGE-base-zh)
        Map<String, List<Double>> origVecs = new HashMap<>();
        Map<String, List<Double>> plannedVecs = new HashMap<>();
        for (BenchQuestion q : answerable) {
            origVecs.put(q.id(), embeddingUtils.embed(q.question()));
            plannedVecs.put(q.id(), embeddingUtils.embed(cachedIntents.get(q.id()).semanticQuery()));
        }

        // Compare 4 retrieval configurations across all 22 answerable questions
        for (BenchQuestion q : answerable) {
            BenchVideo v = videos.get(q.mediaId());
            List<VideoChunk> chunks = builtChunks.get(q.mediaId());
            int fullChars = totalContextChars(v.context().segments());
            long fullTokens = estimateTotalTokens(v.context().segments());
            VideoRetrievalIntent intent = cachedIntents.get(q.id());

            // Config 1: vector_only (original question embedding, pure semantic 1.0)
            List<VideoChunk> vecChunks = rankChunksCustom(chunks, origVecs.get(q.id()),
                    new VideoRetrievalIntent(q.question(), List.of(), List.of()), 1.0, 0.0, 0.0);
            List<VideoContext.VideoSegment> vecSegs = flattenSegments(vecChunks, origVecs.get(q.id()),
                    new VideoRetrievalIntent(q.question(), List.of(), List.of()), 1.0, 0.0, 0.0);
            recordRetrievalRow("vector_only", q, vecChunks, vecSegs, fullChars, fullTokens, null);

            // Config 2: no_intent_plan (production 0.60/0.25/0.15 weights, fallbackTerms, original query embedding)
            List<String> fbTerms = fallbackTerms(q.question());
            VideoRetrievalIntent fbIntent = new VideoRetrievalIntent(q.question(), fbTerms, fbTerms);
            List<VideoChunk> noPlanChunks = rankChunksCustom(chunks, origVecs.get(q.id()), fbIntent, 0.60, 0.25, 0.15);
            List<VideoContext.VideoSegment> noPlanSegs = flattenSegments(noPlanChunks, origVecs.get(q.id()), fbIntent, 0.55, 0.25, 0.20);
            recordRetrievalRow("no_intent_plan", q, noPlanChunks, noPlanSegs, fullChars, fullTokens, null);

            // Config 3: semantic_plus_asr_no_ocr (ablate OCR visualKeywords -> 0)
            VideoRetrievalIntent noOcrIntent = new VideoRetrievalIntent(intent.semanticQuery(), intent.keywords(), List.of());
            List<VideoChunk> noOcrChunks = rankChunksCustom(chunks, plannedVecs.get(q.id()), noOcrIntent, 0.60, 0.25, 0.15);
            List<VideoContext.VideoSegment> noOcrSegs = flattenSegments(noOcrChunks, plannedVecs.get(q.id()), noOcrIntent, 0.55, 0.25, 0.20);
            recordRetrievalRow("intent_no_ocr", q, noOcrChunks, noOcrSegs, fullChars, fullTokens, intent);

            // Config 4: full_multipath (production intent + 0.60/0.25/0.15 + Qdrant)
            List<VideoChunk> fullChunks = rankChunksWithQdrant(q.mediaId(), chunks, plannedVecs.get(q.id()), intent);
            List<VideoContext.VideoSegment> fullSegs = flattenSegments(fullChunks, plannedVecs.get(q.id()), intent, 0.55, 0.25, 0.20);
            recordRetrievalRow("full_multipath", q, fullChunks, fullSegs, fullChars, fullTokens, intent);
        }
    }

    // ==================== MODULE 3B: AGENTIC E2E & CRITIC SELF-CORRECTION ====================
    private void runModule3AgenticE2E() throws Exception {
        List<BenchQuestion> answerable = questions.stream().filter(BenchQuestion::answerable).toList();
        // Run FULL AgentLoopService (maxRounds=2) on all 22 answerable questions (capturing Round-1 vs Final state!)
        for (BenchQuestion q : answerable) {
            BenchVideo v = videos.get(q.mediaId());
            String goal = q.question();
            String freshPrefix = "m3-" + q.id().toLowerCase(Locale.ROOT);
            AgentCheckpointService freshCp = new AgentCheckpointService(
                    createInMemoryRedisTemplate(), json, durableRepo, new AnalysisReuseService(freshPrefix));
            // Pre-populate context & chunks under freshPrefix so chunking isn't re-run
            freshCp.saveContext(q.mediaId(), v.context());
            freshCp.saveChunks(q.mediaId(), builtChunks.get(q.mediaId()));

            AtomicReference<AgentState> round1State = new AtomicReference<>();
            AgentCheckpointService spyingCp = spy(freshCp);
            doAnswer(inv -> {
                AgentState st = inv.getArgument(1);
                if (st != null && st.round() == 1 && st.critique() != null) {
                    round1State.compareAndSet(null, st);
                }
                return inv.callRealMethod();
            }).when(spyingCp).saveCriticState(anyLong(), any(AgentState.class), any(AnalysisMode.class));

            LongVideoContextService m3LongCtx = new LongVideoContextService(
                    liveTelemetry, spyingCp, new VideoChunkingService(deepSeek, embeddingUtils, liveTelemetry), retrievalService);
            VideoContext qCtx = new VideoContext(v.filename(), goal, v.context().segments());
            String traceId = liveTelemetry.start(q.mediaId(), freshPrefix + goal, AnalysisMode.GENERAL);
            liveTelemetry.bind(traceId);
            AgentLoopService loop = new AgentLoopService(
                    deepSeek, m3LongCtx, spyingCp, liveTelemetry, evidenceVerifier, events,
                    2, 120_000, 50_000, 0.0);

            long t0 = System.nanoTime();
            AgentState finalState = null;
            String error = null;
            try {
                finalState = loop.run(q.mediaId(), qCtx, null);
            } catch (Exception e) {
                error = e.getClass().getSimpleName() + ": " + e.getMessage();
            } finally {
                liveTelemetry.flush(traceId);
                liveTelemetry.clear();
            }
            long ms = (System.nanoTime() - t0) / 1_000_000;
            Map<String, Object> traceSnap = liveTelemetry.latest(q.mediaId(), freshPrefix + goal, AnalysisMode.GENERAL);
            @SuppressWarnings("unchecked")
            Map<String, Object> counters = (Map<String, Object>) traceSnap.getOrDefault("counters", Map.of());
            @SuppressWarnings("unchecked")
            Map<String, Object> values = (Map<String, Object>) traceSnap.getOrDefault("values", Map.of());

            AgentState r1 = round1State.get() != null ? round1State.get() : finalState;
            Map<String, Object> r1Eval = r1 != null ? evaluationService.evaluate(qCtx, r1) : Map.of();
            Map<String, Object> finalEval = finalState != null ? evaluationService.evaluate(qCtx, finalState) : Map.of();

            int fullChars = totalContextChars(v.context().segments());
            double selectedChars = values.get("contextChars") instanceof Number n ? n.doubleValue() : 0.0;
            double compression = fullChars > 0 ? Math.max(0.0, 1.0 - selectedChars / fullChars) : 0.0;

            Map<String, Object> row = new LinkedHashMap<>();
            row.put("mode", "full_agentic");
            row.put("questionId", q.id());
            row.put("mediaId", q.mediaId());
            row.put("category", q.category());
            row.put("ok", finalState != null);
            row.put("error", error);
            row.put("rounds", finalState == null ? 0 : finalState.round());
            row.put("round1_passed", r1 != null && r1.critique() != null && r1.critique().passed());
            row.put("final_passed", finalState != null && finalState.critique() != null && finalState.critique().passed());
            row.put("critic_evidence_refreshes", counters.getOrDefault("criticEvidenceRefreshes", 0L));
            row.put("plan_revisions", counters.getOrDefault("planRevisions", 0L));
            row.put("r1_claim_support", r1Eval.getOrDefault("claimEvidenceSupportRate", 0.0));
            row.put("final_claim_support", finalEval.getOrDefault("claimEvidenceSupportRate", 0.0));
            row.put("final_evidence_support", finalEval.getOrDefault("evidenceSupportRate", 0.0));
            row.put("final_timestamp_coverage", finalEval.getOrDefault("timestampCoverageRate", 0.0));
            row.put("structured_valid", finalEval.getOrDefault("structuredValid", false));
            row.put("r1_keyword_cov", r1 != null && r1.result() != null ? round4(keywordCoverage(r1.result().toMarkdown(), q.expectedKeywords())) : 0.0);
            row.put("final_keyword_cov", finalState != null && finalState.result() != null ? round4(keywordCoverage(finalState.result().toMarkdown(), q.expectedKeywords())) : 0.0);
            row.put("full_chars", fullChars);
            row.put("selected_chars", (int) selectedChars);
            row.put("context_compression", round4(compression));
            row.put("latency_ms", ms);
            appendJsonl("agentic_e2e.jsonl", row);
            System.out.printf(Locale.ROOT, "  Agentic E2E %s (%s): rounds=%d r1Pass=%s finalPass=%s claimSup=%.2f kwCov=%.2f comp=%.1f%% ms=%d%n",
                    q.id(), q.category(),
                    finalState == null ? 0 : finalState.round(),
                    r1 != null && r1.critique() != null && r1.critique().passed(),
                    finalState != null && finalState.critique() != null && finalState.critique().passed(),
                    ((Number) finalEval.getOrDefault("claimEvidenceSupportRate", 0.0)).doubleValue(),
                    finalState != null && finalState.result() != null ? keywordCoverage(finalState.result().toMarkdown(), q.expectedKeywords()) : 0.0,
                    compression * 100.0, ms);
        }

        // Full-context baseline (no retrieval pruning, direct full segments -> withinBudget) on 6 paired questions
        List<String> fullCtxIds = List.of("Q02", "Q12", "Q15", "Q18", "Q17", "Q22");
        for (String qid : fullCtxIds) {
            BenchQuestion q = findQuestion(qid);
            BenchVideo v = videos.get(q.mediaId());
            String goal = q.question();
            VideoContext qCtx = new VideoContext(v.filename(), goal, v.context().segments());
            LongVideoContextService bypassCtx = mock(LongVideoContextService.class);
            when(bypassCtx.selectRelevant(any(), any())).thenReturn(qCtx);
            when(bypassCtx.refineForCritique(any(), any(), any(), any())).thenReturn(qCtx);

            AgentCheckpointService freshCp = new AgentCheckpointService(
                    createInMemoryRedisTemplate(), json, durableRepo, new AnalysisReuseService("fc-" + q.id().toLowerCase(Locale.ROOT)));
            AgentLoopService loop = new AgentLoopService(
                    deepSeek, bypassCtx, freshCp, liveTelemetry, evidenceVerifier, events,
                    2, 120_000, 100_000, 0.0);
            String traceId = liveTelemetry.start(q.mediaId(), "fc-" + goal, AnalysisMode.GENERAL);
            liveTelemetry.bind(traceId);
            long t0 = System.nanoTime();
            AgentState st = null;
            String err = null;
            try {
                st = loop.run(q.mediaId(), qCtx, null);
            } catch (Exception e) {
                err = e.getClass().getSimpleName() + ": " + e.getMessage();
            } finally {
                liveTelemetry.flush(traceId);
                liveTelemetry.clear();
            }
            long ms = (System.nanoTime() - t0) / 1_000_000;
            Map<String, Object> eval = st != null ? evaluationService.evaluate(qCtx, st) : Map.of();
            int fullChars = totalContextChars(v.context().segments());

            Map<String, Object> row = new LinkedHashMap<>();
            row.put("mode", "full_context_baseline");
            row.put("questionId", q.id());
            row.put("mediaId", q.mediaId());
            row.put("category", q.category());
            row.put("ok", st != null);
            row.put("error", err);
            row.put("rounds", st == null ? 0 : st.round());
            row.put("final_passed", st != null && st.critique() != null && st.critique().passed());
            row.put("final_claim_support", eval.getOrDefault("claimEvidenceSupportRate", 0.0));
            row.put("final_evidence_support", eval.getOrDefault("evidenceSupportRate", 0.0));
            row.put("final_keyword_cov", st != null && st.result() != null ? round4(keywordCoverage(st.result().toMarkdown(), q.expectedKeywords())) : 0.0);
            row.put("full_chars", fullChars);
            row.put("selected_chars", fullChars);
            row.put("context_compression", 0.0);
            row.put("latency_ms", ms);
            appendJsonl("agentic_e2e.jsonl", row);
        }
    }

    // ==================== MODULE 4A: QDRANT WIRE-LEVEL DEGRADATION ====================
    private void runModule4ADegradation() throws Exception {
        List<BenchQuestion> answerable = questions.stream().filter(BenchQuestion::answerable).toList();

        // Find a guaranteed closed port for connection-refused fault
        int closedPort;
        try (ServerSocket ss = new ServerSocket(0)) {
            closedPort = ss.getLocalPort();
        }

        // Fixed intent DeepSeek spy so Qdrant fault comparison isolates strictly infrastructure degradation
        DeepSeekUtils fixedIntentLlm = mock(DeepSeekUtils.class);
        for (BenchQuestion q : answerable) {
            VideoRetrievalIntent intent = cachedIntents.computeIfAbsent(q.id(), k -> deepSeek.planRetrieval(q.question()));
            when(fixedIntentLlm.planRetrieval(q.question())).thenReturn(intent);
        }

        EmbeddingUtils failingEmbed = new EmbeddingUtils("local", "http://127.0.0.1:" + closedPort + "/v1", "BAAI/bge-base-zh-v1.5");

        Map<String, List<Long>> baselineTop3 = new HashMap<>();

        // 1. normal (N=22)
        baselineTop3.putAll(runDegradationPass("normal", answerable, fixedIntentLlm, embeddingUtils,
                new QdrantVectorStore(true, qdrantUrl, "", "bench_video_chunks"), null));

        // 2. qdrant_refused (N=22) — simulates docker stop / Connection Refused
        runDegradationPass("qdrant_refused", answerable, fixedIntentLlm, embeddingUtils,
                new QdrantVectorStore(true, "http://127.0.0.1:" + closedPort, "", "bench_video_chunks"), baselineTop3);

        // 3. qdrant_blackhole (N=5) — simulates network blackhole / docker pause hitting real 10s readTimeout
        setQdrantFault("blackhole", 11.0);
        try {
            List<BenchQuestion> bhSample = List.of(
                    findQuestion("Q01"), findQuestion("Q07"), findQuestion("Q12"), findQuestion("Q15"), findQuestion("Q22"));
            runDegradationPass("qdrant_blackhole", bhSample, fixedIntentLlm, embeddingUtils,
                    new QdrantVectorStore(true, qdrantUrl, "", "bench_video_chunks"), baselineTop3);
        } finally {
            setQdrantFault("normal", 11.0);
        }

        // 4. qdrant_and_embed_down (N=22) — Level-2 pure keyword + OCR fallback
        runDegradationPass("qdrant_and_embed_down", answerable, fixedIntentLlm, failingEmbed,
                new QdrantVectorStore(true, "http://127.0.0.1:" + closedPort, "", "bench_video_chunks"), baselineTop3);
    }

    private Map<String, List<Long>> runDegradationPass(
            String faultMode,
            List<BenchQuestion> qs,
            DeepSeekUtils intentLlm,
            EmbeddingUtils embedder,
            QdrantVectorStore store,
            Map<String, List<Long>> baselineTop3
    ) throws Exception {
        Map<String, List<Long>> currentTop3 = new HashMap<>();
        VideoEvidenceRetrievalService svc = new VideoEvidenceRetrievalService(intentLlm, embedder, store, liveTelemetry);

        for (BenchQuestion q : qs) {
            List<VideoChunk> chunks = builtChunks.get(q.mediaId());
            String traceId = liveTelemetry.start(q.mediaId(), "deg-" + faultMode + "-" + q.id(), AnalysisMode.GENERAL);
            liveTelemetry.bind(traceId);
            long t0 = System.nanoTime();
            List<VideoContext.VideoSegment> segs = List.of();
            boolean succeeded = false;
            try {
                segs = svc.retrieve(q.mediaId(), q.question(), chunks);
                succeeded = !segs.isEmpty();
            } finally {
                liveTelemetry.flush(traceId);
                liveTelemetry.clear();
            }
            long ms = (System.nanoTime() - t0) / 1_000_000;

            List<Long> top3Chunks = extractOrderedChunkStarts(segs);
            currentTop3.put(q.id(), top3Chunks);
            double recall3 = chunkRecall(top3Chunks, q.goldChunkStarts());
            double mrr = segmentMrr(segs, q.goldSegmentStarts());
            double jaccard = baselineTop3 == null ? 1.0 : jaccard(top3Chunks, baselineTop3.getOrDefault(q.id(), List.of()));

            Map<String, Object> traceSnap = liveTelemetry.latest(q.mediaId(), "deg-" + faultMode + "-" + q.id(), AnalysisMode.GENERAL);
            @SuppressWarnings("unchecked")
            Map<String, Object> counters = (Map<String, Object>) traceSnap.getOrDefault("counters", Map.of());

            Map<String, Object> row = new LinkedHashMap<>();
            row.put("fault_mode", faultMode);
            row.put("questionId", q.id());
            row.put("category", q.category());
            row.put("succeeded", succeeded);
            row.put("recall_at_3", round4(recall3));
            row.put("mrr", round4(mrr));
            row.put("top3_jaccard_vs_normal", round4(jaccard));
            row.put("latency_ms", ms);
            row.put("vectorStoreFallbacks", counters.getOrDefault("vectorStoreFallbacks", 0L));
            row.put("embeddingFallbacks", counters.getOrDefault("embeddingFallbacks", 0L));
            appendJsonl("degradation.jsonl", row);
        }
        System.out.printf(Locale.ROOT, "  Degradation pass %-22s completed (N=%d)%n", faultMode, qs.size());
        return currentTop3;
    }

    // ==================== MODULE 4B: CHECKPOINT 5-POINT CRASH RECOVERY ====================
    private void runModule4BCheckpointRecovery() throws Exception {
        // Test on Video 101 (40-min, 8 chunks) Q03 with REAL DeepSeek + BGE calls and real MyBatis checkpoint persistence
        BenchQuestion q = findQuestion("Q03");
        BenchVideo v = videos.get(q.mediaId());
        String goal = q.question();
        VideoContext ctx = new VideoContext(v.filename(), goal, v.context().segments());

        List<String> scenarios = List.of(
                "no_checkpoint_full_rerun",
                "after_context",
                "after_chunks",
                "after_plan",
                "after_executor",
                "after_critic_round1_retry",
                "redis_down_after_executor"
        );

        // Pre-capture a valid plan and executor draft once for clean, deterministic fault injection
        List<VideoChunk> realChunks = builtChunks.get(q.mediaId());
        VideoContext selectedCtx = longVideoContextService.selectRelevant(q.mediaId(), ctx);
        AgentState.AgentPlan realPlan = deepSeek.plan(selectedCtx, "");
        AnalysisResult realDraft = deepSeek.execute(selectedCtx, realPlan, null, "");
        AgentState.CriticResult simulatedR1Fail = new AgentState.CriticResult(
                false,
                List.of("补充事务内 FOR UPDATE 版本校验的具体片段证据"),
                List.of("补充状态机写入围栏细节"),
                List.of(),
                List.of(1_980_000L));

        // 1. Verify stale execution_version fencing rejection
        boolean fencingBlocked = verifyStaleVersionFencing(q.mediaId());

        for (String scenario : scenarios) {
            int sIdx = scenarios.indexOf(scenario);
            long testMediaId = 900L + sIdx;
            String prefix = "cp-" + sIdx;
            memRedisDown.set(false);
            memRedisHashes.clear();
            memRedisSets.clear();

            AgentCheckpointService cp = new AgentCheckpointService(
                    createInMemoryRedisTemplate(), json, durableRepo, new AnalysisReuseService(prefix));

            AtomicInteger llmCalls = new AtomicInteger();
            AtomicInteger embedCalls = new AtomicInteger();
            AtomicInteger preprocessCalls = new AtomicInteger();

            DeepSeekUtils countingLlm = spy(deepSeek);
            doAnswer(inv -> { llmCalls.incrementAndGet(); return inv.callRealMethod(); }).when(countingLlm).summarizeChunk(any());
            doAnswer(inv -> { llmCalls.incrementAndGet(); return inv.callRealMethod(); }).when(countingLlm).planRetrieval(anyString());
            doAnswer(inv -> { llmCalls.incrementAndGet(); return inv.callRealMethod(); }).when(countingLlm).plan(any(), anyString());
            doAnswer(inv -> { llmCalls.incrementAndGet(); return inv.callRealMethod(); }).when(countingLlm).replan(any(), any(), any(), anyString());
            doAnswer(inv -> { llmCalls.incrementAndGet(); return inv.callRealMethod(); }).when(countingLlm).execute(any(), any(), any(), anyString());
            doAnswer(inv -> { llmCalls.incrementAndGet(); return inv.callRealMethod(); }).when(countingLlm).critique(any(), any(), any(), anyString());

            EmbeddingUtils countingEmbed = spy(embeddingUtils);
            doAnswer(inv -> { embedCalls.incrementAndGet(); return inv.callRealMethod(); }).when(countingEmbed).embed(anyString());

            // Pre-commit checkpoints up to the simulated crash point
            AnalysisTask task = tasks.create(new AnalysisTaskMsg(
                    testMediaId, AnalysisTaskMsg.START_ANALYSIS, "hash-" + testMediaId, goal, "GENERAL"), null);
            assertTrue(tasks.claim(task));
            assertTrue(tasks.startAttempt(task));

            try (var scope = tasks.bindWrites(task)) {
                if (!scenario.equals("no_checkpoint_full_rerun")) {
                    cp.saveContext(testMediaId, ctx);
                }
                if (List.of("after_chunks", "after_plan", "after_executor", "after_critic_round1_retry", "redis_down_after_executor").contains(scenario)) {
                    cp.saveChunks(testMediaId, realChunks);
                }
                if (List.of("after_plan", "after_executor", "after_critic_round1_retry", "redis_down_after_executor").contains(scenario)) {
                    cp.savePlan(testMediaId, goal, AnalysisMode.GENERAL, realPlan);
                }
                if (List.of("after_executor", "redis_down_after_executor").contains(scenario)) {
                    cp.saveExecutionState(testMediaId, new AgentState(goal, realPlan, realDraft, null, 1), AnalysisMode.GENERAL);
                }
                if (scenario.equals("after_critic_round1_retry")) {
                    cp.saveCriticState(testMediaId, new AgentState(goal, realPlan, realDraft, simulatedR1Fail, 1), AnalysisMode.GENERAL);
                }
            }

            // Simulate process crash + startup recovery (bumps execution_version!)
            recovery().recoverBeforeConsumerStarts();
            if (scenario.equals("redis_down_after_executor")) {
                memRedisHashes.clear();
                memRedisSets.clear();
                memRedisDown.set(true); // Redis completely unavailable — must recover from MySQL truth!
            }

            AnalysisTask recovered = tasks.require(task.getTaskId());
            assertTrue(tasks.claim(recovered));
            assertTrue(tasks.startAttempt(recovered));

            VideoChunkingService chunker = new VideoChunkingService(countingLlm, countingEmbed, liveTelemetry);
            VideoEvidenceRetrievalService retSvc = new VideoEvidenceRetrievalService(countingLlm, countingEmbed, qdrantStore, liveTelemetry);
            LongVideoContextService lCtx = new LongVideoContextService(liveTelemetry, cp, chunker, retSvc);
            AgentLoopService loop = new AgentLoopService(
                    countingLlm, lCtx, cp, liveTelemetry, evidenceVerifier, events,
                    2, 120_000, 100_000, 0.0);

            String traceId = liveTelemetry.start(testMediaId, prefix + goal, AnalysisMode.GENERAL);
            liveTelemetry.bind(traceId);
            long t0 = System.nanoTime();
            AgentState resultState;
            try (var scope = tasks.bindWrites(recovered)) {
                // Step 1: check context checkpoint (mirrors AiService.resolveContext)
                VideoContext loadedCtx = cp.loadContext(testMediaId);
                VideoContext runCtx;
                if (loadedCtx == null) {
                    preprocessCalls.incrementAndGet();
                    // Simulate preprocessing cost (~7.64s measured in video-preprocessing benchmark, use 200ms wall wait + record virtual preprocess flag)
                    Thread.sleep(200);
                    cp.saveContext(testMediaId, ctx);
                    runCtx = ctx;
                } else {
                    runCtx = new VideoContext(loadedCtx.source(), goal, loadedCtx.segments(), loadedCtx.warnings());
                }
                resultState = loop.run(testMediaId, runCtx, null);
                tasks.succeed(recovered, resultState);
            } finally {
                liveTelemetry.flush(traceId);
                liveTelemetry.clear();
                memRedisDown.set(false);
            }
            long recoveryMs = (System.nanoTime() - t0) / 1_000_000;
            assertEquals(AnalysisTask.SUCCESS, tasks.require(task.getTaskId()).getStatus());
            Map<String, Object> eval = evaluationService.evaluate(ctx, resultState);

            Map<String, Object> row = new LinkedHashMap<>();
            row.put("scenario", scenario);
            row.put("video_chunks", realChunks.size());
            row.put("preprocess_ran", preprocessCalls.get());
            row.put("llm_calls", llmCalls.get());
            row.put("embed_calls", embedCalls.get());
            row.put("total_model_calls", llmCalls.get() + embedCalls.get());
            row.put("recovery_ms", recoveryMs);
            row.put("rounds", resultState.round());
            row.put("structured_valid", eval.get("structuredValid"));
            row.put("claim_support", eval.get("claimEvidenceSupportRate"));
            row.put("redis_down", scenario.equals("redis_down_after_executor"));
            row.put("stale_version_fencing_blocked", fencingBlocked);
            appendJsonl("checkpoint.jsonl", row);
            System.out.printf(Locale.ROOT, "  Checkpoint %-26s: preprocess=%d llm=%d embed=%d recoveryMs=%d valid=%s%n",
                    scenario, preprocessCalls.get(), llmCalls.get(), embedCalls.get(), recoveryMs, eval.get("structuredValid"));
        }
    }

    private boolean verifyStaleVersionFencing(long mediaId) {
        AnalysisTask old = tasks.create(new AnalysisTaskMsg(
                mediaId + 500, AnalysisTaskMsg.START_ANALYSIS, "fence-hash", "fencing check", "GENERAL"), null);
        assertTrue(tasks.claim(old));
        assertEquals(1, mapper.recoverInterrupted());
        AnalysisTask current = tasks.require(old.getTaskId());
        assertTrue(tasks.claim(current));
        try (var scope = tasks.bindWrites(old)) {
            durableRepo.writeStandalone(mediaId + 500, "plan", "k", "plan", TaskStage.PLAN_COMPLETED, "stale");
            return false;
        } catch (IllegalStateException expected) {
            return true;
        }
    }

    // ==================== MODULE 5: OFFLINE ASYNC QUEUE QPS, BACKLOG, LONG-TAIL TIMEOUT & CAS ====================
    private void runModule5OfflineQueueAndCas() throws Exception {
        // 5A. Burst throughput, queue backlog duration, and long-tail timeout rate (workers=4 vs workers=8, N=24 & N=48)
        for (int workers : List.of(4, 8)) {
            for (int batchSize : List.of(24, 48)) {
                runOfflineBurstScenario(workers, batchSize);
            }
        }
        // 5B. Deterministic admission control check (maxOutstanding=48 -> 409 duplicate + 429 overflow)
        runAdmissionControlCheck(48, 8, 8);
        // 5C. Broker initial-dispatch failure compensation + 5x duplicate delivery CAS idempotency storm
        runBrokerCompensationAndCasStorm(24, 5, 8);
    }

    private void runAdmissionControlCheck(int maxCap, int dupProbes, int overflowProbes) throws Exception {
        jdbc.update("DELETE FROM failed_analysis_tasks");
        jdbc.update("DELETE FROM analysis_tasks");
        reset(mq);
        SendResult okSend = new SendResult();
        okSend.setSendStatus(SendStatus.SEND_OK);
        when(mq.syncSend(eq("analysis"), any(AnalysisTaskMsg.class), anyLong())).thenReturn(okSend);

        AnalysisTaskRecoveryService rec = new AnalysisTaskRecoveryService(
                mapper, mq, "analysis", 5, 2, 600, events, tasks, modelQuota, reuse, 4, 800);
        AnalysisDispatchService dispatch = new AnalysisDispatchService(media, redis, events, tasks, rec, maxCap);

        int accepted = 0, dupBlocked = 0, capBlocked = 0;
        for (int i = 1; i <= maxCap; i++) {
            MediaFile mf = new MediaFile(); mf.setId(80_000L + i); mf.setUserId(1L);
            if (dispatch.submit(mf, GOAL, null) == AnalysisDispatchService.SubmissionResult.ACCEPTED) accepted++;
        }
        for (int i = 1; i <= dupProbes; i++) {
            MediaFile mf = new MediaFile(); mf.setId(80_000L + i); mf.setUserId(1L);
            if (dispatch.submit(mf, GOAL, null) == AnalysisDispatchService.SubmissionResult.DUPLICATE) dupBlocked++;
        }
        for (int i = 1; i <= overflowProbes; i++) {
            MediaFile mf = new MediaFile(); mf.setId(85_000L + i); mf.setUserId(1L);
            if (dispatch.submit(mf, GOAL, null) == AnalysisDispatchService.SubmissionResult.AT_CAPACITY) capBlocked++;
        }
        assertEquals(maxCap, accepted);
        assertEquals(dupProbes, dupBlocked);
        assertEquals(overflowProbes, capBlocked);
        Map<String, Object> row = new LinkedHashMap<>();
        row.put("scenario", "admission_control_409_429");
        row.put("max_outstanding", maxCap);
        row.put("accepted", accepted);
        row.put("duplicate_probes", dupProbes);
        row.put("duplicate_409_blocked", dupBlocked);
        row.put("overflow_probes", overflowProbes);
        row.put("capacity_429_blocked", capBlocked);
        appendJsonl("offline_queue.jsonl", row);
        System.out.printf(Locale.ROOT, "  Admission control: cap=%d accepted=%d dup409=%d/%d cap429=%d/%d%n",
                maxCap, accepted, dupBlocked, dupProbes, capBlocked, overflowProbes);
    }

    private void runOfflineBurstScenario(int workers, int batchSize) throws Exception {
        // Fresh clean task state per run
        jdbc.update("DELETE FROM failed_analysis_tasks");
        jdbc.update("DELETE FROM analysis_tasks");

        BlockingQueue<AnalysisTaskMsg> brokerQueue = new LinkedBlockingQueue<>();
        Map<Long, Long> submitNanos = new ConcurrentHashMap<>();
        Map<Long, Long> startNanos = new ConcurrentHashMap<>();
        Map<Long, Long> endNanos = new ConcurrentHashMap<>();
        Map<Long, CompletableFuture<String>> doneFutures = new ConcurrentHashMap<>();
        AtomicInteger duplicateExecutions = new AtomicInteger();
        Set<Long> seenWork = ConcurrentHashMap.newKeySet();

        // Mock MQ template pushes to real concurrent blocking queue
        reset(mq, ai, checkpoints);
        SendResult okSend = new SendResult();
        okSend.setSendStatus(SendStatus.SEND_OK);
        when(mq.syncSend(eq("analysis"), any(AnalysisTaskMsg.class), anyLong())).thenAnswer(inv -> {
            brokerQueue.offer(inv.getArgument(1));
            return okSend;
        });
        doAnswer(inv -> {
            brokerQueue.offer(inv.getArgument(1));
            return null;
        }).when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));

        Map<Long, AgentState> resultsMap = new ConcurrentHashMap<>();
        when(checkpoints.loadResult(anyLong(), anyString(), any(AnalysisMode.class)))
                .thenAnswer(inv -> resultsMap.get(inv.getArgument(0, Long.class)));

        // Realistic long-tail workload: 80% normal (220-320ms), 15% heavy (600-800ms), 5% long-tail (> 1500ms budget!)
        long taskBudgetMs = 1500L;
        doAnswer(inv -> {
            long mediaId = inv.getArgument(0);
            if (!seenWork.add(mediaId)) duplicateExecutions.incrementAndGet();
            startNanos.putIfAbsent(mediaId, System.nanoTime());
            long idx = mediaId % 20;
            long workMs = (idx == 19) ? 1850L : (idx >= 16 ? 700L : 260L);
            long waited = 0;
            while (waited < workMs) {
                long step = Math.min(50L, workMs - waited);
                Thread.sleep(step);
                waited += step;
                AgentExecutionBudget.check("离线长视频分析");
            }
            resultsMap.put(mediaId, result("offline-done-" + mediaId));
            return null;
        }).when(ai).asyncAnalyze(anyLong(), anyString(), any(AnalysisMode.class));

        // Consumer with 1500ms collaborative budget and consumeTimeout=20m
        VideoAnalysisConsumer consumer = new VideoAnalysisConsumer(
                ai, reuse, redis, checkpoints, mq, failures, media, events,
                "dead", tasks, json, 20, taskBudgetMs, workers);
        AnalysisTaskRecoveryService rec = new AnalysisTaskRecoveryService(
                mapper, mq, "analysis", 5, 2, 600, events, tasks, modelQuota, reuse, workers, 800);
        AnalysisDispatchService dispatch = new AnalysisDispatchService(media, redis, events, tasks, rec, 48);

        ExecutorService workerPool = Executors.newFixedThreadPool(workers);
        AtomicBoolean running = new AtomicBoolean(true);
        for (int w = 0; w < workers; w++) {
            workerPool.submit(() -> {
                while (running.get() || !brokerQueue.isEmpty()) {
                    try {
                        AnalysisTaskMsg msg = brokerQueue.poll(50, TimeUnit.MILLISECONDS);
                        if (msg == null) continue;
                        try {
                            consumer.onMessage(msg);
                        } catch (Exception e) {
                            AnalysisTask cur = tasks.find(msg.getTaskId());
                            if (cur != null && AnalysisTask.RETRYING.equals(cur.getStatus())) {
                                brokerQueue.offer(msg);
                            } else if (cur != null && !cur.isTerminal()) {
                                System.err.println("[M5_WARN] task=" + msg.getTaskId() + " status=" + cur.getStatus() + " err=" + e);
                            }
                        }
                        AnalysisTask cur = tasks.find(msg.getTaskId());
                        if (cur != null && cur.isTerminal()) {
                            endNanos.putIfAbsent(msg.getMediaId(), System.nanoTime());
                            var fut = doneFutures.get(msg.getMediaId());
                            if (fut != null) fut.complete(cur.getStatus());
                        }
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        break;
                    }
                }
            });
        }

        List<Long> acceptLatenciesNs = Collections.synchronizedList(new ArrayList<>());
        AtomicInteger acceptedCount = new AtomicInteger();
        AtomicInteger duplicate409Count = new AtomicInteger();
        AtomicInteger capacity429Count = new AtomicInteger();

        long batchStart = System.nanoTime();
        try (ExecutorService callers = Executors.newFixedThreadPool(batchSize)) {
            CountDownLatch ready = new CountDownLatch(batchSize);
            CountDownLatch go = new CountDownLatch(1);
            List<Future<?>> futs = new ArrayList<>();
            for (int i = 1; i <= batchSize; i++) {
                long mid = 10_000L * workers + i;
                doneFutures.put(mid, new CompletableFuture<>());
                futs.add(callers.submit(() -> {
                    MediaFile mf = new MediaFile();
                    mf.setId(mid);
                    mf.setUserId(1L);
                    ready.countDown();
                    go.await();
                    long t0 = System.nanoTime();
                    submitNanos.put(mid, t0);
                    var res = dispatch.submit(mf, GOAL, null);
                    acceptLatenciesNs.add(System.nanoTime() - t0);
                    if (res == AnalysisDispatchService.SubmissionResult.ACCEPTED) acceptedCount.incrementAndGet();
                    return null;
                }));
            }
            try {
                assertTrue(ready.await(10, TimeUnit.SECONDS));
            } finally {
                go.countDown();
            }
            for (Future<?> f : futs) f.get(15, TimeUnit.SECONDS);

            // Pause consumer consumption momentarily only when probing 429 capacity? No:
            // Submit all batchSize tasks first before starting workers? No, workers run concurrently,
            // so probe 429/409 in a separate deterministic sub-check after burst completes!
            long waitDeadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
            for (var entry : doneFutures.entrySet()) {
                long remMs = Math.max(100, TimeUnit.NANOSECONDS.toMillis(waitDeadline - System.nanoTime()));
                try {
                    entry.getValue().get(remMs, TimeUnit.MILLISECONDS);
                } catch (TimeoutException te) {
                    AnalysisTask st = tasks.latest(entry.getKey(), GOAL, AnalysisMode.GENERAL);
                    throw new IllegalStateException("Task timed out waiting in M5 mediaId=" + entry.getKey()
                            + " status=" + (st == null ? "null" : st.getStatus())
                            + " lastErr=" + (st == null ? "null" : st.getLastError()), te);
                }
            }
        } finally {
            running.set(false);
            workerPool.shutdownNow();
            workerPool.awaitTermination(5, TimeUnit.SECONDS);
        }

        long batchWallNs = endNanos.values().stream().mapToLong(Long::longValue).max().orElse(batchStart) - batchStart;
        double wallSec = batchWallNs / 1e9;
        long succeeded = doneFutures.values().stream().filter(f -> AnalysisTask.SUCCESS.equals(f.join())).count();
        long timedOut = doneFutures.values().stream().filter(f -> AnalysisTask.FAILED.equals(f.join())).count();

        List<Double> acceptMs = acceptLatenciesNs.stream().map(ns -> ns / 1e6).sorted().toList();
        List<Double> backlogMs = submitNanos.keySet().stream()
                .filter(startNanos::containsKey)
                .map(id -> (startNanos.get(id) - submitNanos.get(id)) / 1e6)
                .sorted().toList();
        List<Double> e2eMs = submitNanos.keySet().stream()
                .filter(endNanos::containsKey)
                .map(id -> (endNanos.get(id) - submitNanos.get(id)) / 1e6)
                .sorted().toList();

        Map<String, Object> row = new LinkedHashMap<>();
        row.put("scenario", "burst_queue");
        row.put("workers", workers);
        row.put("batch_size", batchSize);
        row.put("accepted", acceptedCount.get());
        row.put("succeeded", succeeded);
        row.put("long_tail_timeout_count", timedOut);
        row.put("long_tail_timeout_rate", round4((double) timedOut / batchSize));
        row.put("duplicate_409_blocked", duplicate409Count.get());
        row.put("capacity_429_blocked", capacity429Count.get());
        row.put("duplicate_compute_count", duplicateExecutions.get());
        row.put("batch_wall_s", round4(wallSec));
        row.put("throughput_qps", round4(batchSize / wallSec));
        row.put("throughput_tasks_per_min", round4((batchSize / wallSec) * 60.0));
        row.put("accept_p50_ms", round4(percentile(acceptMs, 50)));
        row.put("accept_p95_ms", round4(percentile(acceptMs, 95)));
        row.put("accept_p99_ms", round4(percentile(acceptMs, 99)));
        row.put("backlog_p50_ms", round4(percentile(backlogMs, 50)));
        row.put("backlog_p95_ms", round4(percentile(backlogMs, 95)));
        row.put("backlog_max_ms", round4(backlogMs.isEmpty() ? 0 : backlogMs.get(backlogMs.size() - 1)));
        row.put("e2e_p95_ms", round4(percentile(e2eMs, 95)));
        appendJsonl("offline_queue.jsonl", row);
        System.out.printf(Locale.ROOT, "  Offline burst workers=%d n=%d: QPS=%.2f backlogP95=%.1fms timeoutRate=%.1f%% acceptP95=%.1fms%n",
                workers, batchSize, batchSize / wallSec, percentile(backlogMs, 95), (100.0 * timedOut / batchSize), percentile(acceptMs, 95));
    }

    private void runBrokerCompensationAndCasStorm(int taskCount, int duplicateFactor, int consumerThreads) throws Exception {
        jdbc.update("DELETE FROM failed_analysis_tasks");
        jdbc.update("DELETE FROM analysis_tasks");

        reset(mq, ai, checkpoints);
        List<AnalysisTaskMsg> compensatedSent = Collections.synchronizedList(new ArrayList<>());

        // Phase 1: Initial send fails (simulating Broker timeout / outage)
        when(mq.syncSend(eq("analysis"), any(AnalysisTaskMsg.class), anyLong())).thenAnswer(inv -> {
            Thread.sleep(60); // simulated timeout failure
            throw new IllegalStateException("Simulated Broker unavailable");
        });
        doAnswer(inv -> {
            compensatedSent.add(inv.getArgument(1));
            return null;
        }).when(mq).convertAndSend(eq("analysis"), any(AnalysisTaskMsg.class));

        AnalysisTaskRecoveryService rec = new AnalysisTaskRecoveryService(
                mapper, mq, "analysis", 5, 1, 600, events, tasks, modelQuota, reuse, consumerThreads, 800);
        AnalysisDispatchService dispatch = new AnalysisDispatchService(media, redis, events, tasks, rec, 48);

        List<String> taskIds = new ArrayList<>();
        for (int i = 1; i <= taskCount; i++) {
            MediaFile mf = new MediaFile();
            mf.setId(50_000L + i);
            mf.setUserId(1L);
            assertEquals(AnalysisDispatchService.SubmissionResult.ACCEPTED, dispatch.submit(mf, GOAL, null));
            AnalysisTask pending = tasks.latest(mf.getId(), GOAL, AnalysisMode.GENERAL);
            assertEquals(AnalysisTask.PENDING, pending.getStatus());
            assertEquals(1, pending.getDispatchCount());
            taskIds.add(pending.getTaskId());
        }

        // Phase 2: Broker recovers -> scheduled compensation re-dispatches all PENDING tasks
        jdbc.update("UPDATE analysis_tasks SET next_dispatch_at=?", LocalDateTime.now().minusSeconds(1));
        long compStart = System.nanoTime();
        rec.dispatchPending();
        assertEquals(taskCount, compensatedSent.size());

        // Phase 3: Inject 5x duplicate delivery storm (taskCount * duplicateFactor deliveries across consumerThreads)
        Map<Long, AgentState> resultsMap = new ConcurrentHashMap<>();
        when(checkpoints.loadResult(anyLong(), anyString(), any(AnalysisMode.class)))
                .thenAnswer(inv -> resultsMap.get(inv.getArgument(0, Long.class)));

        AtomicInteger actualComputeCount = new AtomicInteger();
        ConcurrentHashMap<Long, AtomicInteger> perMediaRuns = new ConcurrentHashMap<>();
        doAnswer(inv -> {
            long mid = inv.getArgument(0);
            actualComputeCount.incrementAndGet();
            perMediaRuns.computeIfAbsent(mid, k -> new AtomicInteger()).incrementAndGet();
            Thread.sleep(40);
            resultsMap.put(mid, result("cas-ok-" + mid));
            return null;
        }).when(ai).asyncAnalyze(anyLong(), anyString(), any(AnalysisMode.class));

        VideoAnalysisConsumer consumer = new VideoAnalysisConsumer(
                ai, reuse, redis, checkpoints, mq, failures, media, events,
                "dead", tasks, json, 20, 60_000, consumerThreads);

        List<AnalysisTaskMsg> storm = new ArrayList<>(taskCount * duplicateFactor);
        for (int copy = 0; copy < duplicateFactor; copy++) {
            storm.addAll(compensatedSent);
        }
        Collections.shuffle(storm, new Random(42));

        AtomicInteger casBlockedOrSkipped = new AtomicInteger();
        try (ExecutorService pool = Executors.newFixedThreadPool(consumerThreads)) {
            CountDownLatch go = new CountDownLatch(1);
            List<Future<?>> futs = new ArrayList<>();
            for (AnalysisTaskMsg msg : storm) {
                futs.add(pool.submit(() -> {
                    go.await();
                    try {
                        consumer.onMessage(msg);
                    } catch (IllegalStateException inFlight) {
                        casBlockedOrSkipped.incrementAndGet();
                    }
                    return null;
                }));
            }
            go.countDown();
            for (Future<?> f : futs) f.get(30, TimeUnit.SECONDS);
        }

        long compMs = (System.nanoTime() - compStart) / 1_000_000;
        long completedTasks = taskIds.stream().filter(id -> AnalysisTask.SUCCESS.equals(tasks.require(id).getStatus())).count();
        long maxRunsPerTask = perMediaRuns.values().stream().mapToInt(AtomicInteger::get).max().orElse(0);
        int totalDeliveries = storm.size();
        int duplicateComputes = Math.max(0, actualComputeCount.get() - taskCount);

        assertEquals(taskCount, completedTasks);
        assertEquals(taskCount, actualComputeCount.get());
        assertEquals(1, maxRunsPerTask);

        Map<String, Object> row = new LinkedHashMap<>();
        row.put("scenario", "broker_compensation_cas_storm");
        row.put("tasks", taskCount);
        row.put("compensated_dispatches", compensatedSent.size());
        row.put("total_deliveries", totalDeliveries);
        row.put("duplicate_factor", duplicateFactor);
        row.put("completed_tasks", completedTasks);
        row.put("recovery_rate", round4((double) completedTasks / taskCount));
        row.put("actual_compute_executions", actualComputeCount.get());
        row.put("duplicate_compute_executions", duplicateComputes);
        row.put("duplicate_compute_saved_rate", round4(1.0 - (double) actualComputeCount.get() / totalDeliveries));
        row.put("max_runs_per_task", maxRunsPerTask);
        row.put("in_flight_collisions", casBlockedOrSkipped.get());
        row.put("compensation_to_done_ms", compMs);
        appendJsonl("offline_queue.jsonl", row);
        System.out.printf(Locale.ROOT, "  CAS Storm: tasks=%d deliveries=%d actualCompute=%d dupCompute=%d recovery=%.0f%%%n",
                taskCount, totalDeliveries, actualComputeCount.get(), duplicateComputes, (100.0 * completedTasks / taskCount));
    }

    // ==================== HELPER METHODS ====================

    private record StreamTiming(long ttftMs, long totalMs, int chars) {}

    private StreamTiming callDeepSeekStream(String systemPrompt, String userPrompt) throws Exception {
        JSONObject body = new JSONObject();
        body.put("model", llmModel);
        body.put("stream", true);
        body.put("max_tokens", 1024);
        body.put("messages", List.of(
                Map.of("role", "system", "content", systemPrompt),
                Map.of("role", "user", "content", userPrompt)
        ));
        Request req = new Request.Builder()
                .url(llmBaseUrl + "/chat/completions")
                .addHeader("Authorization", "Bearer " + llmApiKey)
                .post(RequestBody.create(body.toString(), JSON_MEDIA))
                .build();
        long t0 = System.nanoTime();
        long ttft = -1;
        StringBuilder sb = new StringBuilder();
        try (Response resp = rawHttp.newCall(req).execute()) {
            if (!resp.isSuccessful() || resp.body() == null) {
                throw new IllegalStateException("DeepSeek stream failed: " + resp.code());
            }
            try (BufferedReader br = new BufferedReader(new InputStreamReader(resp.body().byteStream(), StandardCharsets.UTF_8))) {
                String line;
                while ((line = br.readLine()) != null) {
                    line = line.trim();
                    if (!line.startsWith("data: ")) continue;
                    String payload = line.substring(6).trim();
                    if ("[DONE]".equals(payload)) break;
                    JSONObject obj = JSON.parseObject(payload);
                    var choices = obj.getJSONArray("choices");
                    if (choices == null || choices.isEmpty()) continue;
                    JSONObject delta = choices.getJSONObject(0).getJSONObject("delta");
                    if (delta == null) continue;
                    String content = delta.getString("content");
                    if (content != null && !content.isEmpty()) {
                        if (ttft < 0) ttft = (System.nanoTime() - t0) / 1_000_000;
                        sb.append(content);
                    }
                }
            }
        }
        long total = (System.nanoTime() - t0) / 1_000_000;
        return new StreamTiming(ttft < 0 ? total : ttft, total, sb.length());
    }

    private void setQdrantFault(String mode, double delaySeconds) throws Exception {
        JSONObject body = new JSONObject();
        body.put("mode", mode);
        body.put("delay_s", delaySeconds);
        Request req = new Request.Builder()
                .url(qdrantUrl + "/_fault")
                .post(RequestBody.create(body.toString(), JSON_MEDIA))
                .build();
        try (Response resp = rawHttp.newCall(req).execute()) {
            assertTrue(resp.isSuccessful(), "Failed to set Qdrant fault mode: " + resp.code());
        }
    }

    private List<VideoChunk> rankChunksWithQdrant(long mediaId, List<VideoChunk> chunks, List<Double> qVec, VideoRetrievalIntent intent) {
        Map<String, Double> remoteScores = new LinkedHashMap<>();
        qdrantStore.search(mediaId, qVec, 6).forEach(h -> remoteScores.put(h.startMs() + ":" + h.endMs(), h.score()));
        return chunks.stream()
                .sorted(Comparator.comparingDouble((VideoChunk c) -> {
                    Double r = remoteScores.get(c.startTime() + ":" + c.endTime());
                    double sem = r != null ? r : cosine(qVec, c.embedding());
                    return sem * 0.60 + termScore(intent.keywords(), searchableText(c)) * 0.25
                            + termScore(intent.visualKeywords(), visualText(c)) * 0.15;
                }).reversed())
                .limit(3)
                .toList();
    }

    private List<VideoChunk> rankChunksCustom(List<VideoChunk> chunks, List<Double> qVec, VideoRetrievalIntent intent,
                                              double wSem, double wKw, double wVis) {
        return chunks.stream()
                .sorted(Comparator.comparingDouble((VideoChunk c) ->
                        cosine(qVec, c.embedding()) * wSem
                                + termScore(intent.keywords(), searchableText(c)) * wKw
                                + termScore(intent.visualKeywords(), visualText(c)) * wVis).reversed())
                .limit(3)
                .toList();
    }

    private List<VideoContext.VideoSegment> flattenSegments(List<VideoChunk> topChunks, List<Double> qVec,
                                                            VideoRetrievalIntent intent, double wChunk, double wTr, double wVis) {
        record ScoredSeg(VideoContext.VideoSegment seg, double score) {}
        List<ScoredSeg> list = new ArrayList<>();
        for (VideoChunk c : topChunks) {
            double cScore = cosine(qVec, c.embedding()) * 0.60
                    + termScore(intent.keywords(), searchableText(c)) * 0.25
                    + termScore(intent.visualKeywords(), visualText(c)) * 0.15;
            for (VideoContext.VideoSegment s : c.rawSegments()) {
                double tr = termScore(intent.keywords(), s.transcript());
                double vis = termScore(intent.visualKeywords(), String.join(" ", s.ocrTexts()));
                list.add(new ScoredSeg(s, cScore * wChunk + tr * wTr + vis * wVis));
            }
        }
        return list.stream()
                .sorted(Comparator.comparingDouble(ScoredSeg::score).reversed()
                        .thenComparingLong(x -> x.seg().startMs()))
                .map(ScoredSeg::seg)
                .toList();
    }

    private void recordRetrievalRow(String config, BenchQuestion q, List<VideoChunk> top3,
                                    List<VideoContext.VideoSegment> rankedSegs,
                                    int fullChars, long fullTokens, VideoRetrievalIntent intent) throws Exception {
        List<Long> top3Starts = top3.stream().map(VideoChunk::startTime).toList();
        int selChars = totalContextChars(rankedSegs);
        long selTokens = estimateTotalTokens(rankedSegs);
        Map<String, Object> row = new LinkedHashMap<>();
        row.put("config", config);
        row.put("questionId", q.id());
        row.put("mediaId", q.mediaId());
        row.put("category", q.category());
        row.put("gold_chunks", q.goldChunkStarts());
        row.put("retrieved_chunks", top3Starts);
        row.put("chunk_recall_at_3", round4(chunkRecall(top3Starts, q.goldChunkStarts())));
        row.put("chunk_hit_all", new HashSet<>(top3Starts).containsAll(q.goldChunkStarts()));
        row.put("segment_mrr", round4(segmentMrr(rankedSegs, q.goldSegmentStarts())));
        row.put("full_chars", fullChars);
        row.put("selected_chars", selChars);
        row.put("char_compression", round4(1.0 - (double) selChars / Math.max(1, fullChars)));
        row.put("full_est_tokens", fullTokens);
        row.put("selected_est_tokens", selTokens);
        row.put("token_compression", round4(1.0 - (double) selTokens / Math.max(1, fullTokens)));
        if (intent != null) {
            row.put("keywords", intent.keywords());
            row.put("visualKeywords", intent.visualKeywords());
        }
        appendJsonl("retrieval_ablation.jsonl", row);
    }

    private BenchQuestion findQuestion(String id) {
        return questions.stream().filter(q -> q.id().equals(id)).findFirst().orElseThrow();
    }

    private static List<Long> extractOrderedChunkStarts(List<VideoContext.VideoSegment> segs) {
        LinkedHashSet<Long> seen = new LinkedHashSet<>();
        for (VideoContext.VideoSegment s : segs) {
            seen.add((s.startMs() / 300_000L) * 300_000L);
        }
        return new ArrayList<>(seen);
    }

    private static double chunkRecall(List<Long> retrieved, List<Long> gold) {
        if (gold.isEmpty()) return 1.0;
        Set<Long> set = new HashSet<>(retrieved);
        long hit = gold.stream().filter(set::contains).count();
        return (double) hit / gold.size();
    }

    private static double segmentMrr(List<VideoContext.VideoSegment> ranked, List<Long> goldStarts) {
        if (goldStarts.isEmpty()) return 0.0;
        Set<Long> gold = new HashSet<>(goldStarts);
        for (int i = 0; i < ranked.size(); i++) {
            if (gold.contains(ranked.get(i).startMs())) {
                return 1.0 / (i + 1);
            }
        }
        return 0.0;
    }

    private static double jaccard(List<Long> a, List<Long> b) {
        Set<Long> sa = new HashSet<>(a);
        Set<Long> sb = new HashSet<>(b);
        if (sa.isEmpty() && sb.isEmpty()) return 1.0;
        Set<Long> inter = new HashSet<>(sa);
        inter.retainAll(sb);
        Set<Long> union = new HashSet<>(sa);
        union.addAll(sb);
        return (double) inter.size() / union.size();
    }

    private static boolean isRefusalText(String text) {
        if (text == null || text.isBlank()) return false;
        String lower = text.toLowerCase(Locale.ROOT);
        List<String> markers = List.of(
                "未提及", "没有提及", "没有提到", "未提到", "未涉及", "没有涉及",
                "没有找到足够依据", "不足以回答", "无法回答", "未包含", "没有包含", "不包含",
                "视频中未", "视频中没有", "找不到相关", "证据不足", "未出现", "没有出现",
                "无相关信息", "无法从视频", "并未提及", "并未提到", "并没有提到",
                "未命中", "未检索到", "无法确认"
        );
        return markers.stream().anyMatch(lower::contains);
    }

    private static double keywordCoverage(String text, List<String> keywords) {
        if (keywords == null || keywords.isEmpty()) return 1.0;
        if (text == null || text.isBlank()) return 0.0;
        String norm = text.toLowerCase(Locale.ROOT).replaceAll("\\s+", "");
        long hits = keywords.stream()
                .map(k -> k.toLowerCase(Locale.ROOT).replaceAll("\\s+", ""))
                .filter(norm::contains)
                .count();
        return (double) hits / keywords.size();
    }

    private static int totalContextChars(List<VideoContext.VideoSegment> segs) {
        return segs.stream().mapToInt(s -> s.transcript().length()
                + s.ocrTexts().stream().mapToInt(String::length).sum()).sum();
    }

    private static long estimateTotalTokens(List<VideoContext.VideoSegment> segs) {
        long sum = 0;
        for (VideoContext.VideoSegment s : segs) {
            sum += AgentTelemetry.estimateTokens(s.transcript());
            for (String o : s.ocrTexts()) sum += AgentTelemetry.estimateTokens(o);
        }
        return sum;
    }

    private static String searchableText(VideoChunk chunk) {
        return String.join(" ", chunk.segmentSummary(), String.join(" ", chunk.keywords()),
                chunk.rawSegments().stream().map(VideoContext.VideoSegment::transcript)
                        .collect(java.util.stream.Collectors.joining(" ")));
    }

    private static String visualText(VideoChunk chunk) {
        return chunk.rawSegments().stream().flatMap(s -> s.ocrTexts().stream())
                .collect(java.util.stream.Collectors.joining(" "));
    }

    private static double termScore(List<String> terms, String content) {
        String normContent = content == null ? "" : content.toLowerCase(Locale.ROOT).replaceAll("\\s+", "");
        List<String> normTerms = terms == null ? List.of() : terms.stream()
                .filter(Objects::nonNull)
                .map(t -> t.toLowerCase(Locale.ROOT).replaceAll("\\s+", ""))
                .filter(t -> !t.isBlank())
                .distinct().toList();
        if (normTerms.isEmpty()) return 0.0;
        long matched = normTerms.stream().filter(normContent::contains).count();
        return (double) matched / normTerms.size();
    }

    private static List<String> fallbackTerms(String query) {
        if (query == null || query.isBlank()) return List.of();
        List<String> terms = Arrays.stream(query.trim().split("[\\s，。！？、,.;:：；!?]+"))
                .map(String::trim).filter(t -> t.length() >= 2).distinct().limit(8).toList();
        return terms.isEmpty() ? List.of(query.trim()) : terms;
    }

    private static double cosine(List<Double> a, List<Double> b) {
        if (a.size() != b.size() || a.isEmpty()) return 0.0;
        double dot = 0, na = 0, nb = 0;
        for (int i = 0; i < a.size(); i++) {
            dot += a.get(i) * b.get(i);
            na += a.get(i) * a.get(i);
            nb += b.get(i) * b.get(i);
        }
        return (na == 0 || nb == 0) ? 0.0 : dot / (Math.sqrt(na) * Math.sqrt(nb));
    }

    private static double percentile(List<Double> sorted, int p) {
        if (sorted.isEmpty()) return 0.0;
        int idx = Math.max(0, Math.min(sorted.size() - 1, (int) Math.ceil(sorted.size() * (p / 100.0)) - 1));
        return sorted.get(idx);
    }

    private static double round4(double v) {
        return Math.round(v * 10_000.0) / 10_000.0;
    }

    private synchronized void appendJsonl(String filename, Map<String, Object> record) throws Exception {
        Path file = outDir.resolve(filename);
        Files.writeString(file, json.writeValueAsString(record) + "\n", StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    }
}
