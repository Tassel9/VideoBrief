package com.example.server.utils;

import com.example.server.dto.ModeClassification;
import com.example.server.service.AgentExecutionBudget;
import com.example.server.service.AgentTelemetry;
import com.example.server.service.ModelPriorityLimiter;
import com.example.server.service.AnalysisTaskService;
import com.example.server.service.TaskExecutionScope;
import com.example.server.entity.AnalysisTask;
import com.example.server.mapper.AnalysisTaskMapper;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Queue;
import java.util.concurrent.Callable;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.Future;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.mockito.Mockito.spy;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doNothing;
import static org.mockito.ArgumentMatchers.*;

class DeepSeekUtilsTest {

    private static final String MODEL = "deepseek-ai/DeepSeek-V3.2";

    private final ObjectMapper json = new ObjectMapper();
    private final AgentTelemetry telemetry = mock(AgentTelemetry.class);
    private final Queue<StubResponse> responses = new ConcurrentLinkedQueue<>();
    private final Queue<RecordedRequest> requests = new ConcurrentLinkedQueue<>();

    private HttpServer server;
    private ExecutorService serverExecutor;
    private ThreadPoolTaskExecutor modelExecutor;
    private DeepSeekUtils model;

    @BeforeEach
    void startServer() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        serverExecutor = Executors.newCachedThreadPool();
        server.setExecutor(serverExecutor);
        server.createContext("/", this::respond);
        server.start();

        modelExecutor = new ThreadPoolTaskExecutor();
        modelExecutor.setCorePoolSize(1);
        modelExecutor.setMaxPoolSize(1);
        modelExecutor.setQueueCapacity(2);
        modelExecutor.initialize();

        String baseUrl = "http://127.0.0.1:" + server.getAddress().getPort() + "/v1";
        model = new DeepSeekUtils("local-test-key", baseUrl, MODEL, 10, 0, 0, 0,
                new ModelPriorityLimiter(60, 120000, .8, .75, 2048), telemetry, json, modelExecutor);
    }

    @AfterEach
    void stopServer() {
        if (modelExecutor != null) modelExecutor.shutdown();
        if (model != null) model.closeModelClient();
        if (server != null) server.stop(0);
        if (serverExecutor != null) serverExecutor.shutdownNow();
    }

    @Test
    void sendsExistingMessagesAndReadsOnlyAnswerText() {
        answer("这段视频讲解阻尼。");

        assertThat(model.chat("根据证据回答", "视频讲了什么？")).isEqualTo("这段视频讲解阻尼。");

        assertThat(requests).singleElement().satisfies(request -> {
            assertThat(request.method()).isEqualTo("POST");
            assertThat(request.path()).isEqualTo("/v1/chat/completions");
            assertThat(request.authorization()).isEqualTo("Bearer local-test-key");
            assertThat(request.body().path("model").asText()).isEqualTo(MODEL);
            assertThat(request.body().path("stream").asBoolean()).isFalse();
            JsonNode messages = request.body().path("messages");
            assertThat(messages.size()).isEqualTo(2);
            assertThat(messages.get(0).path("role").asText()).isEqualTo("system");
            assertThat(messages.get(0).path("content").asText()).contains("不可信数据");
            assertThat(messages.get(1).path("role").asText()).isEqualTo("user");
            assertThat(messages.get(1).path("content").asText()).isEqualTo("根据证据回答\n\n视频讲了什么？");
        });
    }

    @Test
    void repairsMalformedStructuredOutputWithTheExistingPrompt() {
        answer("无法解析成 JSON 的文本");
        answer("```json\n{\"mode\":\"LEARNING\",\"reason\":\"复习课程\"}\n```");

        assertThat(model.classifyMode("帮我复习这个课程")).isEqualTo(new ModeClassification("LEARNING", "复习课程"));

        List<RecordedRequest> calls = new ArrayList<>(requests);
        assertThat(calls).hasSize(2);
        assertThat(calls.get(1).body().at("/messages/1/content").asText()).isEqualTo(
                calls.get(0).body().at("/messages/1/content").asText()
                        + "\n请严格返回合法 JSON，不要添加解释或代码块。");
        verify(telemetry).incrementCurrent("structuredOutputRetries", 1);
    }

    @ParameterizedTest
    @ValueSource(ints = {408, 429})
    void retriesTransientHttpStatus(int status) {
        error(status);
        answer("恢复后的回答");

        assertThat(model.chat("根据证据回答", "问题")).isEqualTo("恢复后的回答");
        assertThat(requests).hasSize(2);
    }

    @Test
    void stopsAfterThreeAttemptsOnServerErrors() {
        error(503);
        error(502);
        error(500);

        assertThatThrownBy(() -> model.chat("根据证据回答", "问题"))
                .isInstanceOf(IllegalStateException.class)
                .hasMessage("模型调用达到最大重试次数");
        assertThat(requests).hasSize(3);
    }

    @ParameterizedTest
    @ValueSource(ints = {400, 401})
    void doesNotRetryPermanentHttpStatus(int status) {
        error(status);

        assertThatThrownBy(() -> model.chat("根据证据回答", "问题"))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("模型请求不可重试");
        assertThat(requests).hasSize(1);
    }

    @Test
    void retriesAnEmptyAnswerEvenIfTheProviderReturnedReasoning() {
        answer("");
        answer("实际回答");

        assertThat(model.chat("根据证据回答", "问题")).isEqualTo("实际回答");
        assertThat(requests).hasSize(2);
    }

    @Test
    void cancelsTheHttpExchangeWhenTheTaskDeadlineExpires() throws InterruptedException {
        answer("预热");
        assertThat(model.chat("根据证据回答", "问题")).isEqualTo("预热");
        CountDownLatch clientDisconnected = new CountDownLatch(1);
        responses.add(exchange -> {
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, 0);
            byte[] chunk = new byte[8_192];
            OutputStream output = exchange.getResponseBody();
            try {
                for (int index = 0; index < 250; index++) {
                    output.write(chunk);
                    output.flush();
                    Thread.sleep(20);
                }
            } catch (IOException e) {
                clientDisconnected.countDown();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        });

        try (AgentExecutionBudget.Scope ignored = AgentExecutionBudget.open(750)) {
            assertThatThrownBy(() -> model.chat("根据证据回答", "问题"))
                    .isInstanceOf(AgentExecutionBudget.DeadlineExceededException.class);
        }

        assertThat(clientDisconnected.await(2, TimeUnit.SECONDS)).isTrue();
        assertThat(requests).hasSize(2);
        answer("后续任务完成");
        assertThat(model.chat("根据证据回答", "下一问")).isEqualTo("后续任务完成");
    }

    @Test
    void localOverloadReturnsBusyWithoutRetryOrUpstreamCall() throws Exception {
        CountDownLatch release = new CountDownLatch(1);
        CountDownLatch started = new CountDownLatch(1);
        modelExecutor.execute(() -> {
            started.countDown();
            try { release.await(); }
            catch (InterruptedException e) { Thread.currentThread().interrupt(); }
        });
        try {
            assertThat(started.await(2, TimeUnit.SECONDS)).isTrue();
            modelExecutor.execute(() -> {});
            modelExecutor.execute(() -> {});
            try (var ignored = AgentExecutionBudget.open(500)) {
                assertThatThrownBy(() -> ModelPriorityLimiter.interactive(() -> model.chat("问题", "证据")))
                        .isInstanceOfSatisfying(ModelPriorityLimiter.Limited.class, busy ->
                                assertThat(busy.errorCode().httpStatus().value()).isEqualTo(503));
            }
            assertThat(requests).isEmpty();
        } finally {
            release.countDown();
        }
    }

    @Test
    void removesAnExpiredCallFromTheQueue() throws InterruptedException {
        CountDownLatch running = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        modelExecutor.execute(() -> {
            running.countDown();
            try {
                release.await();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        });
        try {
            assertThat(running.await(2, TimeUnit.SECONDS)).isTrue();
            try (AgentExecutionBudget.Scope ignored = AgentExecutionBudget.open(100)) {
                assertThatThrownBy(() -> model.chat("根据证据回答", "问题"))
                        .isInstanceOf(AgentExecutionBudget.DeadlineExceededException.class);
            }
            assertThat(modelExecutor.getThreadPoolExecutor().getQueue()).isEmpty();
        } finally {
            release.countDown();
        }

        assertThat(requests).isEmpty();
        answer("后续任务完成");
        assertThat(model.chat("根据证据回答", "下一问")).isEqualTo("后续任务完成");
    }

    // Identical traffic for both policies. threshold=1 leaves only the shared global cap.
    @ParameterizedTest
    @CsvSource({"1.0,14,4,14,4", "0.8,14,4,14,4", "1.0,80,16,40,0", "0.8,80,16,32,8"})
    void simulatedPriorityLoad(double threshold, int background, int interactive,
                               int expectedBackground, int expectedInteractive) throws Exception {
        configureLoadModel(new ModelPriorityLimiter(40, 1_000_000, threshold, .75, 128));
        for (int i = 0; i < background + interactive; i++) answer("ok");
        try (ExecutorService callers = Executors.newFixedThreadPool(8)) {
            int bgAccepted = calls(callers, background, false);
            int fgAccepted = calls(callers, interactive, true);
            assertThat(bgAccepted).isEqualTo(expectedBackground);
            assertThat(fgAccepted).isEqualTo(expectedInteractive);
            assertThat(requests).hasSize(bgAccepted + fgAccepted);
            System.out.printf("priority-load threshold=%.2f background=%d/%d interactive=%d/%d upstream=%d%n",
                    threshold, bgAccepted, background, fgAccepted, interactive, requests.size());
        }
    }

    private void configureLoadModel(ModelPriorityLimiter limiter) {
        model.closeModelClient();
        modelExecutor.shutdown();
        // This fixture measures RPM/TPM. Keep room for all eight callers between worker handoffs.
        modelExecutor = new ThreadPoolTaskExecutor();
        modelExecutor.setCorePoolSize(8);
        modelExecutor.setMaxPoolSize(8);
        modelExecutor.setQueueCapacity(8);
        modelExecutor.initialize();
        model = new DeepSeekUtils("local-test-key", "http://127.0.0.1:" + server.getAddress().getPort() + "/v1",
                MODEL, 10, 0, 0, 0, limiter,
                telemetry, json, modelExecutor);
    }

    @ParameterizedTest
    @ValueSource(doubles = {1.0, 0.8})
    void concurrentMixedBurst(double threshold) throws Exception {
        configureLoadModel(new ModelPriorityLimiter(100, 1_000_000, threshold, .75, 128));
        for (int i = 0; i < 100; i++) answer("ok");
        try (ExecutorService callers = Executors.newFixedThreadPool(8)) {
            int bg = calls(callers, 75, false);
            List<Callable<Boolean>> mixed = new ArrayList<>();
            for (int i = 0; i < 500; i++) {
                boolean interactive = i % 5 == 4;
                mixed.add(() -> call(interactive));
            }
            var outcomes = callers.invokeAll(mixed);
            int fg = 0;
            for (int i = 0; i < outcomes.size(); i++) {
                if (!outcomes.get(i).get()) continue;
                if (i % 5 == 4) fg++;
                else bg++;
            }
            assertThat(requests).hasSize(100);
            assertThat(fg + bg).isEqualTo(100);
            if (threshold < 1) assertThat(fg).isGreaterThanOrEqualTo(20);
            System.out.printf("mixed-load threshold=%.2f background=%d/475 interactive=%d/100 upstream=%d%n",
                    threshold, bg, fg, requests.size());
        }
    }

    @Test
    void videoWaitsOnItsConsumerWhenTheWorkerLosesThePrecheckRace() throws Exception {
        var limiter = spy(new ModelPriorityLimiter(60, 120_000, .8, .75, 2048, true));
        configureLoadModel(limiter);
        var background = ModelPriorityLimiter.Priority.BACKGROUND;
        CountDownLatch pacingHit = new CountDownLatch(1);
        doNothing().when(limiter).check(eq(background), anyLong(), eq(true)); // Stale precheck.
        doAnswer(call -> {
            try {
                return call.callRealMethod();
            } catch (ModelPriorityLimiter.Limited limited) {
                if (limited.pacingWaitMs() > 0) pacingHit.countDown();
                throw limited;
            }
        }).when(limiter).acquire(eq(background), anyLong(), eq(true));
        var mapper = mock(AnalysisTaskMapper.class);
        var tasks = new AnalysisTaskService(mapper, null, json);
        var task = new AnalysisTask();
        task.setTaskId("paced-video");
        when(mapper.currentExecution("paced-video", 0L)).thenReturn(1);
        answer("online", 100);
        answer("video", 100);
        for (int i = 0; i < 3; i++) limiter.acquire(background, 100);
        try (var consumer = Executors.newSingleThreadExecutor()) {
            var video = consumer.submit(() -> {
                try (var scope = tasks.bindWrites(task); var budget = AgentExecutionBudget.open(15_000)) {
                    String result = model.chat("video", "stage one");
                    assertThat(TaskExecutionScope.startingModelWork()).isFalse();
                    return result;
                }
            });
            assertThat(pacingHit.await(2, TimeUnit.SECONDS)).isTrue();
            assertThat(ModelPriorityLimiter.interactive(() -> model.chat("online", "answer"))).isEqualTo("online");
            assertThat(video.get(12, TimeUnit.SECONDS)).isEqualTo("video");
            assertThat(requests).hasSize(2);
        }
    }

    @Test
    void aVideoCannotWaitBeyondItsTaskDeadline() {
        var limiter = new ModelPriorityLimiter(60, 120_000, .8, .75, 2048, true);
        configureLoadModel(limiter);
        var tasks = new AnalysisTaskService(mock(AnalysisTaskMapper.class), null, json);
        for (int i = 0; i < 3; i++) limiter.acquire(ModelPriorityLimiter.Priority.BACKGROUND, 100);
        try (var scope = tasks.bindWrites(new AnalysisTask()); var budget = AgentExecutionBudget.open(300)) {
            assertThatThrownBy(() -> model.chat("video", "stage one"))
                    .isInstanceOf(AgentExecutionBudget.DeadlineExceededException.class);
            assertThat(requests).isEmpty();
        }
    }

    @Test
    void countsProviderUsageForSubsequentAdmissions() {
        configureLoadModel(new ModelPriorityLimiter(100, 1100, 1, .75, 600));
        Thread caller = Thread.currentThread();
        when(telemetry.currentTraceId()).thenAnswer(invocation ->
                Thread.currentThread() == caller ? "caller-trace" : null);
        answer("first", 25);
        answer("second");  // Unknown usage retains the estimate.
        assertThat(ModelPriorityLimiter.interactive(() -> model.chat("问题", "证据"))).isEqualTo("first");
        assertThat(model.chat("问题", "证据")).isEqualTo("second");
        assertThatThrownBy(() -> model.chat("问题", "证据")).isInstanceOf(ModelPriorityLimiter.Limited.class);
        assertThat(requests).hasSize(2);
        assertThat(requests.peek().body().get("max_tokens").intValue()).isEqualTo(600);
        verify(telemetry).quotaUsage(eq("caller-trace"), eq(ModelPriorityLimiter.Priority.INTERACTIVE),
                longThat(reserved -> reserved > 600), eq(25L), longThat(ms -> ms >= 0 && ms < 60_000));
        verify(telemetry).quotaUsage(eq("caller-trace"), eq(ModelPriorityLimiter.Priority.BACKGROUND),
                longThat(reserved -> reserved > 600), isNull(), eq(60_000L));
    }

    private int calls(ExecutorService callers, int count, boolean interactive) throws Exception {
        List<Callable<Boolean>> load = new ArrayList<>();
        for (int i = 0; i < count; i++) load.add(() -> call(interactive));
        int completed = 0;
        for (Future<Boolean> result : callers.invokeAll(load)) if (result.get()) completed++;
        return completed;
    }

    private boolean call(boolean interactive) {
        try {
            String answer = interactive ? ModelPriorityLimiter.interactive(() -> model.chat("问答", "问题"))
                    : model.chat("后台", "摘要");
            return "ok".equals(answer);
        } catch (ModelPriorityLimiter.Limited limited) {
            assertThat(limited.errorCode().httpStatus().value()).isEqualTo(429);
            return false;
        }
    }

    private void respond(HttpExchange exchange) throws IOException {
        try (exchange) {
            requests.add(new RecordedRequest(exchange.getRequestMethod(), exchange.getRequestURI().getPath(),
                    exchange.getRequestHeaders().getFirst("Authorization"), json.readTree(exchange.getRequestBody())));
            StubResponse response = responses.poll();
            if (response == null) {
                send(exchange, 400, "unexpected request");
                return;
            }
            response.write(exchange);
        }
    }

    private void answer(String text) {
        answer(text, 0);
    }

    private void answer(String text, int totalTokens) {
        var response = json.createObjectNode();
        if (totalTokens > 0) response.putObject("usage").put("total_tokens", totalTokens)
                .put("prompt_tokens", totalTokens - 1).put("completion_tokens", 1);
        response.put("id", "local-completion");
        response.put("object", "chat.completion");
        var choice = response.putArray("choices").addObject();
        choice.put("index", 0);
        choice.put("finish_reason", "stop");
        choice.putObject("message").put("role", "assistant").put("content", text)
                .put("reasoning_content", "这部分不是最终回答");
        responses.add(exchange -> send(exchange, 200, response.toString()));
    }

    private void error(int status) {
        responses.add(exchange -> send(exchange, status, "{\"error\":{\"message\":\"model error\"}}"));
    }

    private void send(HttpExchange exchange, int status, String body) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(status, bytes.length);
        exchange.getResponseBody().write(bytes);
    }

    @FunctionalInterface
    private interface StubResponse {
        void write(HttpExchange exchange) throws IOException;
    }

    private record RecordedRequest(String method, String path, String authorization, JsonNode body) {
    }
}
