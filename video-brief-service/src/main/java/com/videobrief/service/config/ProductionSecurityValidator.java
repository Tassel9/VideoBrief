package com.videobrief.service.config;

import org.springframework.beans.factory.InitializingBean;
import org.springframework.context.annotation.Profile;
import org.springframework.core.env.Environment;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.Set;

@Component
@Profile("production")
public class ProductionSecurityValidator implements InitializingBean {
    private static final Set<String> FORBIDDEN_PASSWORDS = Set.of(
            "root", "guest", "password", "minioadmin", "videobrief-local-db",
            "videobrief-local-redis", "videobrief-local-rabbit", "videobrief-local-minio-secret");

    private final Environment environment;

    public ProductionSecurityValidator(Environment environment) {
        this.environment = environment;
    }

    @Override
    public void afterPropertiesSet() {
        requireUser("spring.datasource.username", "root");
        requireSecret("spring.datasource.password", 16);
        requireSecret("spring.data.redis.password", 16);
        requireUser("spring.rabbitmq.username", "guest");
        requireSecret("spring.rabbitmq.password", 16);
        requireUser("minio.access-key", "minioadmin");
        requireSecret("minio.secret-key", 16);
        if ("video-brief-api".equals(environment.getProperty("spring.application.name"))) {
            requireSecret("videobrief.jwt.secret", 32);
        }
    }

    private void requireUser(String name, String forbidden) {
        String value = required(name);
        if (forbidden.equalsIgnoreCase(value)) {
            throw new IllegalStateException(name + " must not use the production-forbidden account");
        }
    }

    private void requireSecret(String name, int minimumBytes) {
        String value = required(name);
        if (value.getBytes(StandardCharsets.UTF_8).length < minimumBytes) {
            throw new IllegalStateException(name + " must contain at least " + minimumBytes + " UTF-8 bytes");
        }
        if (FORBIDDEN_PASSWORDS.contains(value.toLowerCase(Locale.ROOT))) {
            throw new IllegalStateException(name + " uses a production-forbidden default");
        }
    }

    private String required(String name) {
        String value = environment.getProperty(name);
        if (value == null || value.isBlank()) {
            throw new IllegalStateException(name + " is required in production");
        }
        return value;
    }
}
