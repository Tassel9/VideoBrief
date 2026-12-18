package com.example.server.controller;

import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.service.TranscriptionTaskService;
import com.example.server.service.AnalysisDispatchService;
import com.example.server.service.MediaWorkQuota;
import com.example.server.exception.BusinessException;
import static org.junit.jupiter.api.Assertions.assertThrows;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.http.ResponseEntity;
import org.springframework.test.util.ReflectionTestUtils;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class DebugControllerTest {

    @Mock
    private MediaFileMapper mediaFileMapper;

    @Mock
    private TranscriptionTaskService transcriptionTasks;

    @Mock private AnalysisDispatchService dispatch;
    @Mock private MediaWorkQuota mediaWorkQuota;

    private DebugController controller;

    @BeforeEach
    void setUp() {
        controller = new DebugController();
        ReflectionTestUtils.setField(controller, "mediaFileMapper", mediaFileMapper);
        ReflectionTestUtils.setField(controller, "transcriptionTasks", transcriptionTasks);
        ReflectionTestUtils.setField(controller, "analysisDispatch", dispatch);
        ReflectionTestUtils.setField(controller, "mediaWorkQuota", mediaWorkQuota);
    }

    @Test
    void transcribeRejectsOtherUserMedia() {
        when(mediaFileMapper.selectById(1L)).thenReturn(media(1L, 7L));

        assertThrows(BusinessException.class, () -> controller.transcribe(1L, 9L));
        verify(transcriptionTasks, never()).transcribe(1L);
    }

    @Test
    void transcribeAllowsOwner() {
        when(transcriptionTasks.queue(1L)).thenReturn(true);
        when(mediaFileMapper.selectById(1L)).thenReturn(media(1L, 7L));

        String response = controller.transcribe(1L, 7L);

        assertEquals("✅ 提取任务已后台运行！请稍后查看结果。", response);
        verify(mediaWorkQuota).require(7L);
        verify(transcriptionTasks).transcribe(1L);
    }

    @Test
    void downloadRejectsOtherUserMedia() throws Exception {
        when(mediaFileMapper.selectById(1L)).thenReturn(media(1L, 7L));

        ResponseEntity<?> response = controller.download(1L, 9L);

        assertEquals(403, response.getStatusCode().value());
    }

    private MediaFile media(Long id, Long userId) {
        MediaFile media = new MediaFile();
        media.setId(id);
        media.setUserId(userId);
        media.setFilePath("local.mp4");
        return media;
    }
}
