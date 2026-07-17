package com.videobrief.worker.config;

import com.videobrief.service.config.UploadCleanupJob;
import com.videobrief.service.config.UploadOrphanCleanupJob;
import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

import static org.assertj.core.api.Assertions.assertThat;

class UploadCleanupIsolationTest {
    @Test
    void workerProfileDoesNotCreateUploadCleanupJobsWhenDisabled() {
        new ApplicationContextRunner()
                .withPropertyValues("videobrief.upload.cleanup-enabled=false")
                .withUserConfiguration(UploadCleanupJob.class, UploadOrphanCleanupJob.class)
                .run(context -> {
                    assertThat(context).doesNotHaveBean(UploadCleanupJob.class);
                    assertThat(context).doesNotHaveBean(UploadOrphanCleanupJob.class);
                });
    }
}
