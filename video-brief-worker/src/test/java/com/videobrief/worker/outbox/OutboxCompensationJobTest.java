package com.videobrief.worker.outbox;

import com.videobrief.model.entity.AgentRun;
import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.service.OutboxService;
import com.videobrief.service.config.OutboxProperties;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.AgentRunMapper;
import com.videobrief.service.mapper.MessageOutboxMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import org.junit.jupiter.api.Test;
import org.springframework.transaction.TransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.List;
import java.util.function.Consumer;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

class OutboxCompensationJobTest {

    @Test
    void publishedEventIsResetWhenAggregateStillNeedsDispatch() {
        VideoAnalysisTaskMapper taskMapper = mock(VideoAnalysisTaskMapper.class);
        AgentRunMapper runMapper = mock(AgentRunMapper.class);
        MessageOutboxMapper outboxMapper = mock(MessageOutboxMapper.class);
        OutboxService outboxService = mock(OutboxService.class);
        TransactionTemplate transactions = mock(TransactionTemplate.class);
        OutboxProperties properties = new OutboxProperties();
        VideoAnalysisTask task = new VideoAnalysisTask();
        task.setId(7L);
        task.setFileId(8L);
        task.setVersion(3);
        MessageOutbox published = new MessageOutbox();
        published.setStatus("PUBLISHED");
        String eventKey = "a".repeat(64);
        when(taskMapper.selectDispatchCandidates(anyInt(), anyInt())).thenReturn(List.of(task));
        when(runMapper.selectDispatchCandidates(anyInt(), anyInt())).thenReturn(List.of());
        when(runMapper.selectContextReadyCandidates(anyInt())).thenReturn(List.of());
        when(outboxService.eventKey(OutboxService.PARSE_AGGREGATE, 7L,
                "PARSE_COMPENSATION", 3)).thenReturn(eventKey);
        when(outboxMapper.selectByEventKey(eventKey)).thenReturn(published);

        job(taskMapper, runMapper, outboxMapper, outboxService, properties, transactions).compensate();

        verify(outboxMapper).resetForReplay(eventKey);
        verify(outboxService, never()).enqueueParse(anyLong(), anyLong(), anyInt(),
                anyString(), anyString(), anyString());
    }

    @Test
    void contextReadyRunMovesAndEnqueuesInOneTransactionCallback() {
        VideoAnalysisTaskMapper taskMapper = mock(VideoAnalysisTaskMapper.class);
        AgentRunMapper runMapper = mock(AgentRunMapper.class);
        MessageOutboxMapper outboxMapper = mock(MessageOutboxMapper.class);
        OutboxService outboxService = mock(OutboxService.class);
        TransactionTemplate transactions = mock(TransactionTemplate.class);
        OutboxProperties properties = new OutboxProperties();
        AgentRun run = new AgentRun();
        run.setId(11L);
        run.setVersion(4);
        when(taskMapper.selectDispatchCandidates(anyInt(), anyInt())).thenReturn(List.of());
        when(runMapper.selectDispatchCandidates(anyInt(), anyInt())).thenReturn(List.of());
        when(runMapper.selectContextReadyCandidates(anyInt())).thenReturn(List.of(run));
        when(runMapper.markContextReady(11L, 4)).thenReturn(1);
        doAnswer(invocation -> {
            Consumer<TransactionStatus> callback = invocation.getArgument(0);
            callback.accept(mock(TransactionStatus.class));
            return null;
        }).when(transactions).executeWithoutResult(any());

        job(taskMapper, runMapper, outboxMapper, outboxService, properties, transactions).compensate();

        verify(runMapper).markContextReady(11L, 4);
        verify(outboxService).enqueueAgent(11L, 5, "AGENT_CONTEXT_READY",
                "CONTEXT_READY", VideoAnalysisQueueConfig.AGENT_ROUTING_KEY);
    }

    private OutboxCompensationJob job(VideoAnalysisTaskMapper taskMapper,
                                      AgentRunMapper runMapper,
                                      MessageOutboxMapper outboxMapper,
                                      OutboxService outboxService,
                                      OutboxProperties properties,
                                      TransactionTemplate transactions) {
        return new OutboxCompensationJob(taskMapper, runMapper, outboxMapper,
                outboxService, properties, transactions);
    }
}
