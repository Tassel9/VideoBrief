package com.videobrief.worker.provider;

import com.videobrief.worker.domain.MediaModels;

import java.util.List;

public interface TranscriptionProvider {
    List<MediaModels.TranscriptEvidence> transcribe(MediaModels.AudioSlice slice);
    String providerName();
    String modelName();
}
