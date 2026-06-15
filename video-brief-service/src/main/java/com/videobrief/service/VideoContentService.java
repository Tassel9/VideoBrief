package com.videobrief.service;

import com.videobrief.model.vo.VideoStatusVO;

import java.util.List;

/**
 * 视频内容查询服务接口
 */
public interface VideoContentService {

    /**
     * 查询字幕
     */
    List<VideoStatusVO.TranscriptVO> getTranscript(Long userId, Long userVideoId);

    /**
     * 查询摘要
     */
    VideoStatusVO.SummaryVO getSummary(Long userId, Long userVideoId);

    /**
     * 关键词检索字幕
     */
    List<VideoStatusVO.TranscriptVO> searchTranscript(Long userId, Long userVideoId, String keyword);
}
