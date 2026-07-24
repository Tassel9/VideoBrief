package com.videobrief.worker.provider;

import com.videobrief.service.config.AiProviderProperties;
import com.videobrief.worker.domain.MediaModels;
import lombok.RequiredArgsConstructor;
import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.openai.OpenAiChatOptions;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.core.io.FileSystemResource;
import org.springframework.stereotype.Component;
import org.springframework.util.MimeTypeUtils;

import java.util.ArrayList;
import java.util.List;

@Component
@ConditionalOnProperty(name = "videobrief.analysis.vision-provider", havingValue = "openai-compatible")
public class SpringAiVisionOcrProvider implements VisionOcrProvider {
    private final ChatClient chatClient;
    private final AiProviderProperties properties;

    public SpringAiVisionOcrProvider(@Qualifier("visionChatClient") ChatClient chatClient,
                                     AiProviderProperties properties) {
        this.chatClient = chatClient;
        this.properties = properties;
    }

    @Override
    public List<MediaModels.OcrEvidence> recognize(List<MediaModels.KeyFrame> frames) {
        List<MediaModels.OcrEvidence> result = new ArrayList<>();
        OpenAiChatOptions options = OpenAiChatOptions.builder()
                .model(properties.getVision().getModel()).temperature(0.0).build();
        for (MediaModels.KeyFrame frame : frames) {
            OcrResponse response = chatClient.prompt()
                    .options(options)
                    .system("You are an OCR engine. Return only visible text and confidence. Do not infer hidden content.")
                    .user(user -> user.text("Extract all readable text from this video frame.")
                            .media(MimeTypeUtils.IMAGE_JPEG, new FileSystemResource(frame.path())))
                    .call().entity(OcrResponse.class);
            result.add(new MediaModels.OcrEvidence(frame.index(), frame.timestampMs(), null,
                    response == null || response.text() == null ? "" : response.text().trim(),
                    response != null ? response.confidence() : null));
        }
        return result;
    }

    @Override public String providerName() { return "openai-compatible"; }
    @Override public String modelName() { return properties.getVision().getModel(); }

    public record OcrResponse(String text, Double confidence) {}
}
