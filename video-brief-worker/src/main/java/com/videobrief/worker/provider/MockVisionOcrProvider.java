package com.videobrief.worker.provider;

import com.videobrief.worker.domain.MediaModels;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.util.List;

@Component
@ConditionalOnProperty(name = "videobrief.analysis.vision-provider", havingValue = "mock", matchIfMissing = true)
public class MockVisionOcrProvider implements VisionOcrProvider {
    @Override
    public List<MediaModels.OcrEvidence> recognize(List<MediaModels.KeyFrame> frames) {
        return frames.stream().map(frame -> new MediaModels.OcrEvidence(frame.index(), frame.timestampMs(),
                null, "Mock OCR frame " + frame.index(), 1.0)).toList();
    }

    @Override public String providerName() { return "mock"; }
    @Override public String modelName() { return "mock-vision-v2"; }
}
