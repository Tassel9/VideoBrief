package com.videobrief.service.impl;

import com.baomidou.mybatisplus.extension.plugins.pagination.Page;
import com.videobrief.model.vo.VideoListRow;
import com.videobrief.service.OutboxService;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.MinioService;
import com.videobrief.service.config.UploadStorageProperties;
import com.videobrief.service.config.VideoMediaValidator;
import com.videobrief.service.mapper.FileObjectMapper;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import org.junit.jupiter.api.Test;
import org.redisson.api.RedissonClient;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class VideoUploadListQueryTest {
    @Test
    void listUsesSingleJoinedMapperQueryWithoutFileOrTaskNPlusOne() {
        FileObjectMapper files = mock(FileObjectMapper.class);
        UserVideoMapper videos = mock(UserVideoMapper.class);
        VideoAnalysisTaskMapper tasks = mock(VideoAnalysisTaskMapper.class);
        VideoListRow row = new VideoListRow();
        row.setId(1L);
        row.setFileName("one.mp4");
        row.setStatus("SUCCESS");
        Page<VideoListRow> page = new Page<>(1, 10);
        page.setRecords(List.of(row));
        when(videos.selectVideoPage(org.mockito.ArgumentMatchers.any(),
                org.mockito.ArgumentMatchers.eq(7L), org.mockito.ArgumentMatchers.isNull())).thenReturn(page);
        VideoUploadServiceImpl service = new VideoUploadServiceImpl(files, videos, tasks,
                mock(MinioService.class), mock(RedissonClient.class), mock(TransactionTemplate.class),
                mock(AnalysisProperties.class), mock(OutboxService.class), new UploadStorageProperties(),
                mock(VideoMediaValidator.class));

        var result = service.listVideos(7L, 1, 10, null);

        assertEquals(1, result.size());
        assertEquals("one.mp4", result.get(0).getFileName());
        verify(videos).selectVideoPage(org.mockito.ArgumentMatchers.any(),
                org.mockito.ArgumentMatchers.eq(7L), org.mockito.ArgumentMatchers.isNull());
        verifyNoInteractions(files, tasks);
    }
}
