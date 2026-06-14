package com.videobrief.api.config;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

import java.time.Duration;

@Data
@Validated
@ConfigurationProperties(prefix = "videobrief.jwt")
public class JwtProperties {

    @NotBlank(message = "JWT secret must not be blank")
    private String secret;

    @NotNull(message = "JWT access expire must not be null")
    private Duration accessExpire = Duration.ofHours(2);

    @NotNull(message = "JWT refresh expire must not be null")
    private Duration refreshExpire = Duration.ofDays(7);
}
