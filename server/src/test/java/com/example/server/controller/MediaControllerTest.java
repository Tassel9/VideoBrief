package com.example.server.controller;

import com.example.server.service.*;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class MediaControllerTest {
    @Test
    void deletionDelegatesOwnershipAndCleanupToMediaService() {
        MediaService media = mock(MediaService.class);
        MediaController controller = new MediaController(mock(ChunkUploadService.class), mock(MediaIngestService.class), media);
        assertEquals(0, controller.delete(1L, 7L).code());
        verify(media).deleteOwnedMedia(1L, 7L);
    }

    @Test
    void deletionDoesNotHideOwnershipFailure() {
        MediaService media = mock(MediaService.class);
        MediaController controller = new MediaController(mock(ChunkUploadService.class), mock(MediaIngestService.class), media);
        doThrow(new SecurityException("无权删除")).when(media).deleteOwnedMedia(1L, 9L);
        assertThrows(SecurityException.class, () -> controller.delete(1L, 9L));
    }
}
