package com.videobrief.worker.config;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AiProviderProperties;
import com.videobrief.worker.domain.MediaModels;
import com.videobrief.worker.provider.SpringAiAgentModelProvider;
import com.videobrief.worker.provider.SpringAiTranscriptionProvider;
import com.videobrief.worker.provider.SpringAiVisionOcrProvider;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class OpenAiCompatibleClientsTest {

    @TempDir
    Path tempDir;

    @Test
    void usesIndependentBaseUrlsKeysModelsAndParsesStructuredResponses() throws Exception {
        Stub asr = stub("{\"text\":\"spoken words\"}");
        Stub vision = stub(chatResponse("vision-model", "{\"text\":\"slide title\",\"confidence\":0.98}"));
        Stub chat = stub(chatResponse("chat-model", "{\"steps\":[{\"stepKey\":\"summary\",\"stepType\":\"SUMMARY\",\"dependencies\":[],\"instruction\":\"summarize\"}]}"));
        try {
            AiProviderProperties properties = properties(asr, vision, chat);
            OpenAiCompatibleConfig config = new OpenAiCompatibleConfig();

            Path audio = Files.write(tempDir.resolve("audio.wav"), new byte[]{1, 2, 3});
            SpringAiTranscriptionProvider transcription = new SpringAiTranscriptionProvider(
                    config.transcriptionModel(properties), properties);
            assertEquals("spoken words", transcription.transcribe(
                    new MediaModels.AudioSlice(0, 0, 1_000, audio)).get(0).content());

            Path frame = Files.write(tempDir.resolve("frame.jpg"), new byte[]{4, 5, 6});
            SpringAiVisionOcrProvider ocr = new SpringAiVisionOcrProvider(
                    config.visionChatClient(properties), properties);
            assertEquals("slide title", ocr.recognize(List.of(
                    new MediaModels.KeyFrame(0, 500, frame))).get(0).content());

            VideoContextSegment context = new VideoContextSegment();
            context.setStartMs(0L);
            context.setEndMs(1_000L);
            context.setEvidenceIds("[\"asr:1:0\"]");
            SpringAiAgentModelProvider agent = new SpringAiAgentModelProvider(
                    config.agentChatClient(properties), new ObjectMapper(), properties);
            assertEquals("summary", agent.plan("brief", List.of("SUMMARY"), List.of(context))
                    .steps().get(0).stepKey());

            assertRequest(asr, "/v1/audio/transcriptions", "Bearer asr-key", "asr-model");
            assertRequest(vision, "/v1/chat/completions", "Bearer vision-key", "vision-model");
            assertRequest(chat, "/v1/chat/completions", "Bearer chat-key", "chat-model");
        } finally {
            asr.close();
            vision.close();
            chat.close();
        }
    }

    private void assertRequest(Stub stub, String path, String authorization, String model) {
        assertEquals(path, stub.path.get());
        assertEquals(authorization, stub.authorization.get());
        assertTrue(stub.body.get().contains(model));
    }

    private AiProviderProperties properties(Stub asr, Stub vision, Stub chat) {
        AiProviderProperties value = new AiProviderProperties();
        value.setTranscription(endpoint(asr, "asr-key", "asr-model"));
        value.setVision(endpoint(vision, "vision-key", "vision-model"));
        value.setChat(endpoint(chat, "chat-key", "chat-model"));
        return value;
    }

    private AiProviderProperties.Endpoint endpoint(Stub stub, String key, String model) {
        return new AiProviderProperties.Endpoint("http://127.0.0.1:" + stub.server.getAddress().getPort(), key, model);
    }

    private Stub stub(String response) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        Stub stub = new Stub(server);
        server.createContext("/", exchange -> respond(exchange, response, stub));
        server.start();
        return stub;
    }

    private void respond(HttpExchange exchange, String response, Stub stub) throws IOException {
        stub.path.set(exchange.getRequestURI().getPath());
        stub.authorization.set(exchange.getRequestHeaders().getFirst("Authorization"));
        stub.body.set(new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
        byte[] payload = response.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(200, payload.length);
        exchange.getResponseBody().write(payload);
        exchange.close();
    }

    private String chatResponse(String model, String content) throws Exception {
        String escaped = new ObjectMapper().writeValueAsString(content);
        return "{\"id\":\"stub\",\"object\":\"chat.completion\",\"created\":1,\"model\":\""
                + model + "\",\"choices\":[{\"index\":0,\"message\":{\"role\":\"assistant\",\"content\":"
                + escaped + "},\"finish_reason\":\"stop\"}],\"usage\":{\"prompt_tokens\":1,\"completion_tokens\":1,\"total_tokens\":2}}";
    }

    private static final class Stub implements AutoCloseable {
        private final HttpServer server;
        private final AtomicReference<String> path = new AtomicReference<>();
        private final AtomicReference<String> authorization = new AtomicReference<>();
        private final AtomicReference<String> body = new AtomicReference<>("");

        private Stub(HttpServer server) { this.server = server; }
        @Override public void close() { server.stop(0); }
    }
}
