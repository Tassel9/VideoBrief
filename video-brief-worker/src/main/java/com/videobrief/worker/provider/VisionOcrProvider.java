package com.videobrief.worker.provider;

import com.videobrief.worker.domain.MediaModels;

import java.util.List;

public interface VisionOcrProvider {
    List<MediaModels.OcrEvidence> recognize(List<MediaModels.KeyFrame> frames);
    String providerName();
    String modelName();
}
