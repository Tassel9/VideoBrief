package com.videobrief.api.config;

import com.videobrief.common.utils.JwtUtils;
import jakarta.annotation.PostConstruct;
import lombok.RequiredArgsConstructor;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Configuration;

@Configuration
@RequiredArgsConstructor
@EnableConfigurationProperties(JwtProperties.class)
public class JwtConfig {

    private final JwtProperties jwtProperties;

    @PostConstruct
    public void init() {
        JwtUtils.configure(
                jwtProperties.getSecret(),
                jwtProperties.getAccessExpire().toMillis(),
                jwtProperties.getRefreshExpire().toMillis());
    }
}
