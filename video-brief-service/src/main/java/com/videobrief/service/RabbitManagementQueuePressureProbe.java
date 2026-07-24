package com.videobrief.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.service.config.AdmissionProperties;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.autoconfigure.amqp.RabbitProperties;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Base64;

@Component
@Slf4j
@ConditionalOnProperty(prefix = "videobrief.admission", name = "sampler-enabled", havingValue = "true")
public class RabbitManagementQueuePressureProbe implements QueuePressureProbe {
    private final AdmissionProperties properties;
    private final RabbitProperties rabbitProperties;
    private final ObjectMapper objectMapper;
    private final HttpClient httpClient = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(1)).build();

    public RabbitManagementQueuePressureProbe(AdmissionProperties properties,
                                              RabbitProperties rabbitProperties,
                                              ObjectMapper objectMapper) {
        this.properties = properties;
        this.rabbitProperties = rabbitProperties;
        this.objectMapper = objectMapper;
    }

    @Override
    public QueueDepth probe() {
        try {
            QueueNumbers parse = depth(VideoAnalysisQueueConfig.QUEUE);
            QueueNumbers agent = depth(VideoAnalysisQueueConfig.AGENT_QUEUE);
            return new QueueDepth(parse.ready(), parse.unacked(), agent.ready(), agent.unacked(), true);
        } catch (Exception e) {
            log.warn("RabbitMQ management pressure probe unavailable: {}", e.getMessage());
            return QueueDepth.unavailable();
        }
    }

    private QueueNumbers depth(String queue) throws Exception {
        String base = properties.getRabbitManagementUrl().replaceAll("/+$", "");
        String configuredVhost = rabbitProperties.getVirtualHost();
        String vhost = URLEncoder.encode(
                configuredVhost == null || configuredVhost.isBlank() ? "/" : configuredVhost,
                StandardCharsets.UTF_8);
        String name = URLEncoder.encode(queue, StandardCharsets.UTF_8);
        String credentials = rabbitProperties.getUsername() + ":" + rabbitProperties.getPassword();
        HttpRequest request = HttpRequest.newBuilder(URI.create(base + "/api/queues/" + vhost + "/" + name))
                .timeout(Duration.ofSeconds(1))
                .header("Authorization", "Basic " + Base64.getEncoder()
                        .encodeToString(credentials.getBytes(StandardCharsets.UTF_8)))
                .GET().build();
        HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
        if (response.statusCode() != 200) {
            throw new IllegalStateException("management status " + response.statusCode());
        }
        JsonNode json = objectMapper.readTree(response.body());
        return new QueueNumbers(json.path("messages_ready").asLong(),
                json.path("messages_unacknowledged").asLong());
    }

    private record QueueNumbers(long ready, long unacked) {}
}
