package com.videobrief.service.impl;

import cn.hutool.core.util.StrUtil;
import com.videobrief.common.exception.BizException;
import com.videobrief.model.entity.TranscriptSegment;
import com.videobrief.model.entity.UserVideo;
import com.videobrief.model.entity.VideoSummary;
import com.videobrief.model.vo.VideoStatusVO;
import com.videobrief.service.VideoContentService;
import com.videobrief.service.mapper.TranscriptSegmentMapper;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoSummaryMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.util.Collections;
import java.util.List;
import java.util.stream.Collectors;

/**
 * 视频内容查询服务实现
 */
@Service
@Slf4j
@RequiredArgsConstructor
public class VideoContentServiceImpl implements VideoContentService {

    private final UserVideoMapper userVideoMapper;
    private final TranscriptSegmentMapper transcriptSegmentMapper;
    private final VideoSummaryMapper videoSummaryMapper;

    @Override
    public List<VideoStatusVO.TranscriptVO> getTranscript(Long userId, Long userVideoId) {
        Long fileId = validateAndGetFileId(userId, userVideoId);
        List<TranscriptSegment> segments = transcriptSegmentMapper.selectByFileId(fileId);
        return segments.stream()
                .map(s -> VideoStatusVO.TranscriptVO.builder()
                        .segmentIndex(s.getSegmentIndex())
                        .startTime(s.getStartTime())
                        .endTime(s.getEndTime())
                        .content(s.getContent())
                        .build())
                .collect(Collectors.toList());
    }

    @Override
    public VideoStatusVO.SummaryVO getSummary(Long userId, Long userVideoId) {
        Long fileId = validateAndGetFileId(userId, userVideoId);
        VideoSummary summary = videoSummaryMapper.selectLatestByFileId(fileId);
        if (summary == null) {
            return VideoStatusVO.SummaryVO.builder()
                    .summary("摘要尚未生成")
                    .keywords(Collections.emptyList())
                    .chapters(Collections.emptyList())
                    .build();
        }
        return VideoStatusVO.SummaryVO.builder()
                .summary(summary.getSummary())
                .keywords(parseKeywords(summary.getKeywords()))
                .chapters(parseChapters(summary.getChapters()))
                .build();
    }

    @Override
    public List<VideoStatusVO.TranscriptVO> searchTranscript(Long userId, Long userVideoId, String keyword) {
        if (StrUtil.isBlank(keyword) || keyword.length() > 200) {
            throw new BizException("搜索词不合法");
        }
        // 转义 LIKE 特殊字符
        String escaped = escapeLikeKeyword(keyword);

        Long fileId = validateAndGetFileId(userId, userVideoId);
        List<TranscriptSegment> segments = transcriptSegmentMapper.searchByKeyword(fileId, escaped, 50);
        return segments.stream()
                .map(s -> VideoStatusVO.TranscriptVO.builder()
                        .segmentIndex(s.getSegmentIndex())
                        .startTime(s.getStartTime())
                        .endTime(s.getEndTime())
                        .content(s.getContent())
                        .build())
                .collect(Collectors.toList());
    }

    private Long validateAndGetFileId(Long userId, Long userVideoId) {
        UserVideo userVideo = userVideoMapper.selectById(userVideoId);
        if (userVideo == null) {
            throw new BizException("视频不存在");
        }
        if (!userVideo.getUserId().equals(userId)) {
            throw new BizException(403, "无权访问该视频");
        }
        return userVideo.getFileId();
    }

    private String escapeLikeKeyword(String keyword) {
        return keyword.replace("\\", "\\\\")
                      .replace("%", "\\%")
                      .replace("_", "\\_");
    }

    @SuppressWarnings("unchecked")
    private List<String> parseKeywords(String keywordsJson) {
        if (StrUtil.isBlank(keywordsJson)) return Collections.emptyList();
        try {
            // 简单 JSON 解析（假设格式为 ["k1","k2"]）
            String trimmed = keywordsJson.trim();
            if (trimmed.startsWith("[") && trimmed.endsWith("]")) {
                return List.of(trimmed.substring(1, trimmed.length() - 1)
                        .replace("\"", "")
                        .split(","));
            }
        } catch (Exception e) {
            log.warn("Failed to parse keywords: {}", keywordsJson);
        }
        return Collections.emptyList();
    }

    @SuppressWarnings("unchecked")
    private List<VideoStatusVO.ChapterVO> parseChapters(String chaptersJson) {
        if (StrUtil.isBlank(chaptersJson)) return Collections.emptyList();
        try {
            // Mock: 返回空，M4 完善 JSON 解析
            return Collections.emptyList();
        } catch (Exception e) {
            log.warn("Failed to parse chapters: {}", chaptersJson);
        }
        return Collections.emptyList();
    }
}
