package com.videobrief.service.config;

import org.springframework.amqp.core.*;
import org.springframework.amqp.support.converter.MessageConverter;
import org.springframework.amqp.support.converter.SimpleMessageConverter;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * RabbitMQ 队列配置 — 视频解析任务
 */
@Configuration
public class VideoAnalysisQueueConfig {

    public static final String EXCHANGE = "video.analysis.exchange";
    public static final String QUEUE = "video.analysis.queue";
    public static final String RETRY_30S_QUEUE = "video.analysis.retry.30s";
    public static final String RETRY_2M_QUEUE = "video.analysis.retry.2m";
    public static final String RETRY_10M_QUEUE = "video.analysis.retry.10m";
    public static final String DLQ = "video.analysis.dlq";
    public static final String ROUTING_KEY = "video.analysis";
    public static final String RETRY_30S_RK = "video.analysis.retry.30s";
    public static final String RETRY_2M_RK = "video.analysis.retry.2m";
    public static final String RETRY_10M_RK = "video.analysis.retry.10m";
    public static final String DLQ_RK = "video.analysis.dlq";
    public static final String AGENT_QUEUE = "video.agent.v2.queue";
    public static final String AGENT_ROUTING_KEY = "video.agent.v2";
    public static final String AGENT_RETRY_QUEUE = "video.agent.v2.retry.30s";
    public static final String AGENT_RETRY_ROUTING_KEY = "video.agent.v2.retry.30s";

    @Bean
    public MessageConverter videoMessageConverter() {
        SimpleMessageConverter converter = new SimpleMessageConverter();
        converter.addAllowedListPatterns("com.videobrief.model.message.*", "java.lang.*", "java.time.*");
        return converter;
    }

    @Bean
    public TopicExchange videoAnalysisExchange() {
        return new TopicExchange(EXCHANGE, true, false);
    }

    @Bean
    public Queue videoAnalysisQueue() {
        return QueueBuilder.durable(QUEUE)
                .deadLetterExchange(EXCHANGE)
                .deadLetterRoutingKey(DLQ_RK)
                .build();
    }

    @Bean
    public Binding videoAnalysisBinding() {
        return BindingBuilder.bind(videoAnalysisQueue())
                .to(videoAnalysisExchange())
                .with(ROUTING_KEY);
    }

    @Bean
    public Queue retry30sQueue() {
        return QueueBuilder.durable(RETRY_30S_QUEUE)
                .ttl(30_000)
                .deadLetterExchange(EXCHANGE)
                .deadLetterRoutingKey(ROUTING_KEY)
                .build();
    }

    @Bean
    public Binding retry30sBinding() {
        return BindingBuilder.bind(retry30sQueue())
                .to(videoAnalysisExchange())
                .with(RETRY_30S_RK);
    }

    @Bean
    public Queue retry2mQueue() {
        return QueueBuilder.durable(RETRY_2M_QUEUE)
                .ttl(120_000)
                .deadLetterExchange(EXCHANGE)
                .deadLetterRoutingKey(ROUTING_KEY)
                .build();
    }

    @Bean
    public Binding retry2mBinding() {
        return BindingBuilder.bind(retry2mQueue())
                .to(videoAnalysisExchange())
                .with(RETRY_2M_RK);
    }

    @Bean
    public Queue retry10mQueue() {
        return QueueBuilder.durable(RETRY_10M_QUEUE)
                .ttl(600_000)
                .deadLetterExchange(EXCHANGE)
                .deadLetterRoutingKey(ROUTING_KEY)
                .build();
    }

    @Bean
    public Binding retry10mBinding() {
        return BindingBuilder.bind(retry10mQueue())
                .to(videoAnalysisExchange())
                .with(RETRY_10M_RK);
    }

    @Bean
    public Queue dlqQueue() {
        return QueueBuilder.durable(DLQ).build();
    }

    @Bean
    public Binding dlqBinding() {
        return BindingBuilder.bind(dlqQueue())
                .to(videoAnalysisExchange())
                .with(DLQ_RK);
    }

    @Bean
    public Queue agentQueue() {
        return QueueBuilder.durable(AGENT_QUEUE)
                .deadLetterExchange(EXCHANGE)
                .deadLetterRoutingKey(DLQ_RK)
                .build();
    }

    @Bean
    public Binding agentBinding() {
        return BindingBuilder.bind(agentQueue()).to(videoAnalysisExchange()).with(AGENT_ROUTING_KEY);
    }

    @Bean
    public Queue agentRetryQueue() {
        return QueueBuilder.durable(AGENT_RETRY_QUEUE)
                .ttl(30_000)
                .deadLetterExchange(EXCHANGE)
                .deadLetterRoutingKey(AGENT_ROUTING_KEY)
                .build();
    }

    @Bean
    public Binding agentRetryBinding() {
        return BindingBuilder.bind(agentRetryQueue()).to(videoAnalysisExchange()).with(AGENT_RETRY_ROUTING_KEY);
    }
}
