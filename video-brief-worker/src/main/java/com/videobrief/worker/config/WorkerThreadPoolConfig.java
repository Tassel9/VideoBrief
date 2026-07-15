package com.videobrief.worker.config;

import com.videobrief.service.config.AnalysisProperties;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;

import java.util.concurrent.ThreadPoolExecutor;

/**
 * Worker 线程池配置 — 限制解析任务并发
 */
@Configuration
@RequiredArgsConstructor
public class WorkerThreadPoolConfig {
    private final AnalysisProperties properties;

    @Bean("mediaExecutor")
    public ThreadPoolTaskExecutor mediaExecutor() {
        var value = properties.getExecutors();
        return executor(value.getMediaCore(), value.getMediaMax(), value.getMediaQueue(), "media-");
    }

    @Bean("aiExecutor")
    public ThreadPoolTaskExecutor aiExecutor() {
        var value = properties.getExecutors();
        return executor(value.getAiCore(), value.getAiMax(), value.getAiQueue(), "ai-");
    }

    @Bean({"agentExecutor", "analysisExecutor"})
    public ThreadPoolTaskExecutor agentExecutor() {
        var value = properties.getExecutors();
        return executor(value.getAgentCore(), value.getAgentMax(), value.getAgentQueue(), "agent-");
    }

    private ThreadPoolTaskExecutor executor(int core, int max, int queue, String prefix) {
        ThreadPoolTaskExecutor executor = new ThreadPoolTaskExecutor();
        executor.setCorePoolSize(core);
        executor.setMaxPoolSize(max);
        executor.setQueueCapacity(queue);
        executor.setKeepAliveSeconds(60);
        executor.setThreadNamePrefix(prefix);
        executor.setRejectedExecutionHandler(new ThreadPoolExecutor.AbortPolicy());
        executor.setWaitForTasksToCompleteOnShutdown(true);
        executor.setAwaitTerminationSeconds(30);
        executor.initialize();
        return executor;
    }
}
