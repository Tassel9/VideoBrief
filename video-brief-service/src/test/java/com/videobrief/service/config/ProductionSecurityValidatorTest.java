package com.videobrief.service.config;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

import static org.assertj.core.api.Assertions.assertThat;

class ProductionSecurityValidatorTest {
    private final ApplicationContextRunner runner = new ApplicationContextRunner()
            .withUserConfiguration(ProductionSecurityValidator.class)
            .withPropertyValues("spring.profiles.active=production");

    @Test
    void rejectsWeakProductionSecrets() {
        runner.withPropertyValues(
                "spring.application.name=video-brief-api",
                "spring.datasource.username=root",
                "spring.datasource.password=root",
                "spring.data.redis.password=password",
                "spring.rabbitmq.username=guest",
                "spring.rabbitmq.password=guest",
                "minio.access-key=minioadmin",
                "minio.secret-key=minioadmin",
                "videobrief.jwt.secret=secret")
                .run(context -> assertThat(context).hasFailed());
    }

    @Test
    void acceptsStrongApiSecretsAndRequiresJwtOnlyForApi() {
        String[] strong = {
                "spring.datasource.username=videobrief_app",
                "spring.datasource.password=db-password-2026-strong",
                "spring.data.redis.password=redis-password-2026-strong",
                "spring.rabbitmq.username=videobrief_mq",
                "spring.rabbitmq.password=rabbit-password-2026-strong",
                "minio.access-key=videobrief_storage",
                "minio.secret-key=minio-password-2026-strong"
        };
        runner.withPropertyValues(strong)
                .withPropertyValues(
                        "spring.application.name=video-brief-api",
                        "videobrief.jwt.secret=jwt-secret-at-least-thirty-two-bytes-2026")
                .run(context -> assertThat(context).hasNotFailed());
        runner.withPropertyValues(strong)
                .withPropertyValues("spring.application.name=video-brief-worker")
                .run(context -> assertThat(context).hasNotFailed());
    }
}
