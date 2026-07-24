package com.videobrief.worker.consumer;

import com.rabbitmq.client.Channel;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.worker.service.AnalysisTaskService;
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

/**
 * RabbitMQ 视频解析任务消费者
 */
@Component
@Profile("!maintenance")
@Slf4j
public class AnalysisTaskConsumer {

    private final AnalysisTaskService analysisTaskService;
    private final MessageConverter videoMessageConverter;

    public AnalysisTaskConsumer(
            AnalysisTaskService analysisTaskService,
            @Qualifier("videoMessageConverter") MessageConverter videoMessageConverter) {
        this.analysisTaskService = analysisTaskService;
        this.videoMessageConverter = videoMessageConverter;
    }

    @RabbitListener(
            queues = VideoAnalysisQueueConfig.QUEUE,
            containerFactory = "parseListenerFactory",
            ackMode = "MANUAL",
            messageConverter = "videoMessageConverter"
    )
    public void onMessage(Message message, Channel channel,
                          @Header(AmqpHeaders.DELIVERY_TAG) long deliveryTag) {
        Long taskId = null;
        try {
            taskId = taskId(videoMessageConverter.fromMessage(message));
            log.info("Received analysis task: taskId={}", taskId);
            analysisTaskService.executeAnalysis(taskId);
            channel.basicAck(deliveryTag, false);
        } catch (Exception e) {
            log.error("Consumer error for taskId={}", taskId, e);
            try {
                // 未知异常 NACK 不重回队列，进入 DLQ
                channel.basicNack(deliveryTag, false, false);
            } catch (IOException ioException) {
                log.error("NACK failed", ioException);
            }
        }
    }

    private Long taskId(Object payload) {
        if (payload instanceof Long value) return value;
        if (payload instanceof Integer value) return value.longValue();
        if (payload instanceof VideoParseRequestedV2 value && value.getTaskId() != null) {
            return value.getTaskId();
        }
        throw new IllegalArgumentException("Unsupported parse message: "
                + (payload == null ? "null" : payload.getClass().getName()));
    }
}
