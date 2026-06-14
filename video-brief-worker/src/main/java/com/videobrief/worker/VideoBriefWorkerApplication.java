package com.videobrief.worker;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/**
 * VideoBrief Worker 启动类
 */
@SpringBootApplication(scanBasePackages = "com.videobrief")
public class VideoBriefWorkerApplication {

    public static void main(String[] args) {
        SpringApplication.run(VideoBriefWorkerApplication.class, args);
    }
}
