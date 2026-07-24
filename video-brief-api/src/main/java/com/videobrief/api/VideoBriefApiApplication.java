package com.videobrief.api;

import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

@SpringBootApplication(scanBasePackages = "com.videobrief")
@MapperScan("com.videobrief.service.mapper")
@EnableScheduling
public class VideoBriefApiApplication {
    public static void main(String[] args) {
        SpringApplication.run(VideoBriefApiApplication.class, args);
    }
}
