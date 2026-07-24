package com.videobrief.worker.consumer;

import com.rabbitmq.client.Channel;
import com.videobrief.model.message.AgentRunMessage;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.worker.service.AgentWorkflowService;
import lombok.extern.slf4j.Slf4j;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.support.converter.MessageConverter;
import org.springframework.amqp.support.AmqpHeaders;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.messaging.handler.annotation.Header;
import org.springframework.stereotype.Component;
import org.springframework.context.annotation.Profile;

import java.io.IOException;

@Component
@Profile("!maintenance")
@Slf4j
public class AgentRunConsumer {
    private final AgentWorkflowService workflowService;
    private final MessageConverter videoMessageConverter;

    public AgentRunConsumer(
            AgentWorkflowService workflowService,
            @Qualifier("videoMessageConverter") MessageConverter videoMessageConverter) {
        this.workflowService = workflowService;
        this.videoMessageConverter = videoMessageConverter;
    }

    @RabbitListener(
            queues = VideoAnalysisQueueConfig.AGENT_QUEUE,
            containerFactory = "agentListenerFactory",
            ackMode = "MANUAL",
            messageConverter = "videoMessageConverter"
    )
    public void onMessage(Message rawMessage, Channel channel,
                          @Header(AmqpHeaders.DELIVERY_TAG) long deliveryTag) {
        try {
            Object payload = videoMessageConverter.fromMessage(rawMessage);
            if (!(payload instanceof AgentRunMessage message)) {
                throw new IllegalArgumentException("Unsupported agent message: "
                        + (payload == null ? "null" : payload.getClass().getName()));
            }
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
