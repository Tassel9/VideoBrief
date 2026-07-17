package com.videobrief.service.config;

import com.videobrief.common.exception.BizException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.*;

class VideoMediaValidatorTest {
    @TempDir
    Path tempRoot;

    @Test
    void missingFfprobeFailsClosedEvenForCommandLikeFileName() throws Exception {
        UploadStorageProperties properties = new UploadStorageProperties();
        properties.setFfprobePath(tempRoot.resolve("missing-ffprobe").toString());
        properties.setFfprobeTimeoutSeconds(1);
        Path media = Files.writeString(tempRoot.resolve("video;touch-owned.mp4"), "not-video");

        assertThrows(BizException.class, () -> new VideoMediaValidator(properties).validate(media));
    }

    @Test
    void timedOutFfprobeIsForciblyDestroyedAndFailsClosed() throws Exception {
        UploadStorageProperties properties = new UploadStorageProperties();
        properties.setFfprobeTimeoutSeconds(1);
        Process process = mock(Process.class);
        when(process.getInputStream()).thenReturn(new ByteArrayInputStream(new byte[0]));
        when(process.getErrorStream()).thenReturn(new ByteArrayInputStream(new byte[0]));
        when(process.waitFor(1, TimeUnit.SECONDS)).thenReturn(false);
        VideoMediaValidator validator = new VideoMediaValidator(properties) {
            @Override
            Process start(List<String> command) {
                return process;
            }
        };

        BizException error = assertThrows(BizException.class,
                () -> validator.validate(tempRoot.resolve("slow.mp4")));

        assertTrue(error.getMessage().contains("超时"));
        verify(process).destroyForcibly();
    }
}
