package com.videobrief.worker.config;

import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.AcknowledgeMode;
import org.springframework.amqp.rabbit.connection.ConnectionFactory;
import org.springframework.boot.autoconfigure.amqp.SimpleRabbitListenerContainerFactoryConfigurer;
import org.springframework.test.util.ReflectionTestUtils;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.Mockito.mock;

class RabbitListenerFactoriesConfigTest {
    @Test
    void createsIndependentManualAckFactories() {
        RabbitListenerFactoriesConfig config = new RabbitListenerFactoriesConfig();
        var configurer = mock(SimpleRabbitListenerContainerFactoryConfigurer.class);
        var connectionFactory = mock(ConnectionFactory.class);

        var parse = config.parseListenerFactory(configurer, connectionFactory);
        var agent = config.agentListenerFactory(configurer, connectionFactory);

        assertEquals(2, ReflectionTestUtils.getField(parse, "concurrentConsumers"));
        assertEquals(2, ReflectionTestUtils.getField(parse, "maxConcurrentConsumers"));
        assertEquals(2, ReflectionTestUtils.getField(agent, "concurrentConsumers"));
        assertEquals(4, ReflectionTestUtils.getField(agent, "maxConcurrentConsumers"));
        assertEquals(1, ReflectionTestUtils.getField(parse, "prefetchCount"));
        assertEquals(1, ReflectionTestUtils.getField(agent, "prefetchCount"));
        assertEquals(AcknowledgeMode.MANUAL, ReflectionTestUtils.getField(parse, "acknowledgeMode"));
        assertEquals(AcknowledgeMode.MANUAL, ReflectionTestUtils.getField(agent, "acknowledgeMode"));
    }
}
