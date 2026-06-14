package com.videobrief.api;

import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

@SpringBootApplication(scanBasePackages = "com.videobrief")
@MapperScan("com.videobrief.service.mapper")
public class VideoBriefApiApplication {
    public static void main(String[] args) {
        SpringApplication.run(VideoBriefApiApplication.class, args);
    }
}
