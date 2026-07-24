package com.videobrief.worker.provider;

import com.videobrief.worker.domain.MediaModels;
import lombok.RequiredArgsConstructor;
import org.springframework.ai.audio.transcription.TranscriptionModel;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.core.io.FileSystemResource;
import org.springframework.beans.factory.annotation.Qualifier;
import com.videobrief.service.config.AiProviderProperties;
import org.springframework.stereotype.Component;

import java.util.List;

@Component
@ConditionalOnProperty(name = "videobrief.analysis.transcription-provider", havingValue = "openai-compatible")
public class SpringAiTranscriptionProvider implements TranscriptionProvider {
    private final TranscriptionModel transcriptionModel;
    private final AiProviderProperties properties;

    public SpringAiTranscriptionProvider(@Qualifier("transcriptionModel") TranscriptionModel transcriptionModel,
                                         AiProviderProperties properties) {
        this.transcriptionModel = transcriptionModel;
        this.properties = properties;
    }

    @Override
    public List<MediaModels.TranscriptEvidence> transcribe(MediaModels.AudioSlice slice) {
        String text = transcriptionModel.transcribe(new FileSystemResource(slice.path()));
        return List.of(new MediaModels.TranscriptEvidence(slice.index(), slice.startMs(), slice.endMs(),
                text == null ? "" : text.trim(), null));
    }

    @Override public String providerName() { return "openai-compatible"; }
    @Override public String modelName() { return properties.getTranscription().getModel(); }
}
