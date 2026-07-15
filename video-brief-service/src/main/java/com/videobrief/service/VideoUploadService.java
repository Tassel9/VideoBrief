package com.videobrief.service;

import com.videobrief.model.dto.VideoUploadDTO;
import com.videobrief.model.vo.UploadResultVO;
import com.videobrief.model.vo.VideoVO;

import java.io.InputStream;
import java.util.List;

/**
 * 视频上传服务接口
 */
public interface VideoUploadService {

    /**
     * 普通上传：创建或复用视频记录
     *
     * @param userId      当前用户 ID
     * @param dto         上传参数
     * @param inputStream 文件输入流
     * @return 上传结果
     */
    UploadResultVO createOrReuseVideo(Long userId, VideoUploadDTO dto, InputStream inputStream);

    /**
     * 仅尝试复用已经持久化的文件；未命中时返回 null，且不会读取或上传文件流。
     */
    UploadResultVO reuseExistingVideo(Long userId, VideoUploadDTO dto);

    /**
     * 查询当前用户的视频列表
     *
     * @param userId  当前用户 ID
     * @param page    页码
     * @param size    每页大小
     * @param keyword 搜索关键词
     * @return 视频列表
     */
    List<VideoVO> listVideos(Long userId, int page, int size, String keyword);

    /**
     * 获取视频详情
     *
     * @param userId     当前用户 ID
     * @param userVideoId 用户视频 ID
     * @return 视频详情
     */
    VideoVO getVideoDetail(Long userId, Long userVideoId);
}
