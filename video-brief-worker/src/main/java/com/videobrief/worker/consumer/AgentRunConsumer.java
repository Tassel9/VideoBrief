package com.videobrief.worker.consumer;

import com.rabbitmq.client.Channel;
import com.videobrief.model.message.AgentRunMessage;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.worker.service.AgentWorkflowService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.amqp.support.AmqpHeaders;
import org.springframework.messaging.handler.annotation.Header;
import org.springframework.stereotype.Component;

import java.io.IOException;

@Component
@Slf4j
@RequiredArgsConstructor
public class AgentRunConsumer {
    private final AgentWorkflowService workflowService;

    @RabbitListener(queues = VideoAnalysisQueueConfig.AGENT_QUEUE, ackMode = "MANUAL")
    public void onMessage(AgentRunMessage message, Channel channel,
                          @Header(AmqpHeaders.DELIVERY_TAG) long deliveryTag) {
        try {
            if (message == null || message.getSchemaVersion() != 2 || message.getRunId() == null) {
                throw new IllegalArgumentException("Unsupported agent message");
            }
            workflowService.execute(message.getRunId(), message.getTrigger());
            channel.basicAck(deliveryTag, false);
        } catch (Exception e) {
            log.error("Agent consumer failed", e);
            try { channel.basicNack(deliveryTag, false, false); }
            catch (IOException ioException) { log.error("Agent NACK failed", ioException); }
        }
    }
}
