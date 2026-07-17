package com.videobrief.worker;

import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

/**
 * VideoBrief Worker 启动类
 */
@SpringBootApplication(scanBasePackages = "com.videobrief")
@MapperScan("com.videobrief.service.mapper")
@EnableScheduling
public class VideoBriefWorkerApplication {

    public static void main(String[] args) {
        SpringApplication.run(VideoBriefWorkerApplication.class, args);
    }
}
