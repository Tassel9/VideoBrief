package com.example.server.service;

import com.example.server.entity.MediaFile;
import com.example.server.utils.MinioUtils;
import com.example.server.common.ErrorCode;
import com.example.server.exception.BusinessException;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;

@Service
public class MediaIngestService {

    private final MinioUtils minioUtils;
    private final MediaService mediaService;

    public MediaIngestService(MinioUtils minioUtils,
                              MediaService mediaService) {
        this.minioUtils = minioUtils;
        this.mediaService = mediaService;
    }

    public MediaFile ingestFile(MultipartFile file, Long userId) throws Exception {
        if (file == null || file.isEmpty()) throw new IllegalArgumentException("上传文件不能为空");

        String filename = mediaService.normalizeVideoFilename(file.getOriginalFilename());
        String md5 = mediaService.calculateMd5(file);
        String fileUrl = minioUtils.uploadFile(file);
        return mediaService.saveUploadedMedia(filename, fileUrl, userId, md5);
    }

    /** 首版不开放任意 URL 下载，避免首次 DNS 校验被重定向或重新解析绕过。 */
    public MediaFile ingestUrl(String url, Long userId) {
        throw new BusinessException(ErrorCode.FORBIDDEN, "视频链接导入暂未开放，请上传本地视频");
    }
}
