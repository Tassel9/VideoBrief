package com.example.server.service;

import com.example.server.dto.*;
import com.example.server.entity.AnalysisTask;
import com.example.server.utils.*;
import org.junit.jupiter.api.Test;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import java.nio.file.Path;
import java.util.*;
import java.util.concurrent.RejectedExecutionException;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class AnalysisCompletenessTest extends AnalysisTaskTestSupport {
    @Test void aFailedAsrSegmentCannotSilentlyProducePartialSuccess() {
        AliyunAsrUtils asr=mock(AliyunAsrUtils.class);
        when(asr.audioToText("audio_000.mp3")).thenReturn("第一段");
        when(asr.audioToText("audio_001.mp3")).thenThrow(new IllegalStateException("HTTP 503"));
        var transcription=new SegmentedTranscriptionService(asr,mock(AgentTelemetry.class));
        var error=assertThrows(SegmentedTranscriptionService.IncompleteTranscriptionException.class,
                ()->transcription.transcribeSegments(List.of(Path.of("audio_000.mp3"),Path.of("audio_001.mp3")),null));
        assertTrue(error.getMessage().contains("60-120秒"));
        assertTrue(AnalysisTaskService.errorMessage(error).contains("60-120秒"));
    }
    @Test void successfulAsrPreservesEverySegmentAndItsTimeRange() {
        AliyunAsrUtils asr=mock(AliyunAsrUtils.class);
        when(asr.audioToText("audio_000.mp3")).thenReturn("第一段");
        when(asr.audioToText("audio_001.mp3")).thenReturn("第二段");
        var transcription=new SegmentedTranscriptionService(asr,mock(AgentTelemetry.class));
        var segments=transcription.transcribeSegments(List.of(Path.of("audio_000.mp3"),Path.of("audio_001.mp3")),null);
        assertEquals(2,segments.size()); assertEquals(60000,segments.get(1).startMs());
    }
    VideoContextService contexts() {
        return new VideoContextService(mock(SegmentedTranscriptionService.class),mock(OcrUtils.class),mock(MinioUtils.class),
                mock(ThreadPoolTaskExecutor.class),mock(ThreadPoolTaskExecutor.class),mock(AgentTelemetry.class),600,600);
    }
    VideoContextService.BranchResult<TranscriptSegment> audio(Exception error) {
        return new VideoContextService.BranchResult<>(error==null?List.of(new TranscriptSegment(0,60000,"语音")):List.of(),error);
    }
    VideoContextService.BranchResult<VideoContextService.FramePart> frames(Exception error) {
        return new VideoContextService.BranchResult<>(error==null?List.of(new VideoContextService.FramePart(0,"板书","frame.jpg")):List.of(),error);
    }
    @Test void missingAsrRangesAreNotHiddenBySuccessfulOcr() {
        var error=new SegmentedTranscriptionService.IncompleteTranscriptionException("缺失60-120秒",new IllegalStateException("503"));
        assertThrows(SegmentedTranscriptionService.IncompleteTranscriptionException.class,
                ()->contexts().finishContext("video",GOAL,null,audio(error),frames(null),new ArrayList<>(),new ArrayList<>()));
    }
    @Test void permittedAudioOnlyFallbackCarriesAnExplicitWarning() {
        VideoContext context=contexts().finishContext("video",GOAL,null,audio(null),frames(new IllegalStateException("OCR unavailable")),
                new ArrayList<>(),new ArrayList<>());
        assertTrue(context.warnings().getFirst().contains("画面文字提取失败"));
        assertEquals("语音",context.transcriptText());
    }
    @Test void permittedVisualOnlyFallbackCarriesAnExplicitWarning() {
        VideoContext context=contexts().finishContext("video",GOAL,null,audio(new IllegalStateException("no audio track")),frames(null),
                new ArrayList<>(),new ArrayList<>());
        assertTrue(context.warnings().getFirst().contains("语音提取失败"));
    }
    @Test void executorRejectionCannotBeTurnedIntoFallbackSuccess() {
        assertThrows(IllegalStateException.class,()->contexts().finishContext("video",GOAL,null,
                audio(new RejectedExecutionException("busy")),frames(null),new ArrayList<>(),new ArrayList<>()));
    }
    @Test void warningsSurvivePersistenceEvenWhenCriticPasses() {
        AnalysisTask task=create(); tasks.claim(task);
        when(checkpoints.loadContext(7L)).thenReturn(new VideoContext("video",GOAL,List.of(),List.of("画面内容缺失")));
        tasks.succeed(task,result("报告"));
        AgentState saved=tasks.result(tasks.require(task.getTaskId()));
        assertEquals(List.of("画面内容缺失"),saved.warnings());
        assertTrue(TaskStatus.completed(saved).result().contains("画面内容缺失"));
    }
    @Test void legacyCheckpointJsonRemainsReadableWithoutWarnings() throws Exception {
        VideoContext context=json.readValue("{\"source\":\"video\",\"userGoal\":\"总结\",\"segments\":[]}",VideoContext.class);
        assertTrue(context.warnings().isEmpty());
        String old=json.writeValueAsString(result("旧结果")).replace(",\"warnings\":[]","");
        assertTrue(json.readValue(old,AgentState.class).warnings().isEmpty());
    }
    @Test void selectingRelevantContextPreservesItsWarnings() {
        var relevant=new LongVideoContextService(mock(AgentTelemetry.class),checkpoints,mock(VideoChunkingService.class),mock(VideoEvidenceRetrievalService.class));
        VideoContext input=new VideoContext("video",GOAL,List.of(new VideoContext.VideoSegment(0,60000,"语音",List.of(),List.of())),List.of("画面内容缺失"));
        assertEquals(input.warnings(),relevant.selectRelevant(input).warnings());
    }
}
