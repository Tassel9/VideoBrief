package com.videobrief.worker.provider;

import com.videobrief.worker.domain.MediaModels;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.List;

@Component
@ConditionalOnProperty(name = "videobrief.analysis.transcription-provider", havingValue = "mock", matchIfMissing = true)
public class MockTranscriptionProvider implements TranscriptionProvider {
    @Override
    public List<MediaModels.TranscriptEvidence> transcribe(MediaModels.AudioSlice slice) {
        List<MediaModels.TranscriptEvidence> result = new ArrayList<>();
        long window = 30_000;
        int local = 0;
        for (long start = slice.startMs(); start < slice.endMs(); start += window) {
            long end = Math.min(slice.endMs(), start + window);
            int index = slice.index() * 10_000 + local++;
            result.add(new MediaModels.TranscriptEvidence(index, start, end,
                    "Mock ASR segment " + index + " from " + start + "ms to " + end + "ms", 1.0));
        }
        return result;
    }

    @Override public String providerName() { return "mock"; }
    @Override public String modelName() { return "mock-transcription-v2"; }
}
