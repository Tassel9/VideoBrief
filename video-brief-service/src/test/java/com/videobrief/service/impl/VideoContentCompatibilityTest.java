package com.videobrief.service.impl;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.UserVideo;
import com.videobrief.model.entity.VideoSummary;
import com.videobrief.service.mapper.TranscriptSegmentMapper;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoSummaryMapper;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class VideoContentCompatibilityTest {
    @Test
    void parsesComplexJacksonJsonAndConvertsMillisecondsToSeconds() {
        UserVideoMapper users = mock(UserVideoMapper.class);
        TranscriptSegmentMapper transcripts = mock(TranscriptSegmentMapper.class);
        VideoSummaryMapper summaries = mock(VideoSummaryMapper.class);
        UserVideo video = new UserVideo();
        video.setUserId(1L);
        video.setFileId(2L);
        when(users.selectById(3L)).thenReturn(video);
        VideoSummary summary = new VideoSummary();
        summary.setSummary("overview");
        summary.setKeywords("[\"中文,关键词\",\"quoted \\\"value\\\"\"]");
        summary.setChapters("[{\"title\":\"第一章\",\"startMs\":1500,\"endMs\":3250,\"summary\":\"内容\"}]");
        when(summaries.selectLatestByFileId(2L)).thenReturn(summary);
        VideoContentServiceImpl service = new VideoContentServiceImpl(users, transcripts, summaries,
                new ObjectMapper());

        var result = service.getSummary(1L, 3L);

        assertEquals("中文,关键词", result.getKeywords().get(0));
        assertEquals("quoted \"value\"", result.getKeywords().get(1));
        assertEquals(1.5, result.getChapters().get(0).getStart());
        assertEquals(3.25, result.getChapters().get(0).getEnd());
    }

    @Test
    void invalidFieldDegradesWithoutLosingSummary() {
        UserVideoMapper users = mock(UserVideoMapper.class);
        VideoSummaryMapper summaries = mock(VideoSummaryMapper.class);
        UserVideo video = new UserVideo();
        video.setUserId(1L);
        video.setFileId(2L);
        when(users.selectById(3L)).thenReturn(video);
        VideoSummary summary = new VideoSummary();
        summary.setSummary("still visible");
        summary.setKeywords("invalid");
        summary.setChapters("[]");
        when(summaries.selectLatestByFileId(2L)).thenReturn(summary);
        VideoContentServiceImpl service = new VideoContentServiceImpl(users,
                mock(TranscriptSegmentMapper.class), summaries, new ObjectMapper());

        var result = service.getSummary(1L, 3L);

        assertEquals("still visible", result.getSummary());
        assertTrue(result.getKeywords().isEmpty());
    }
}
