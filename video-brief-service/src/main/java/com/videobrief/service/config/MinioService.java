package com.videobrief.service.config;

import cn.hutool.core.util.StrUtil;
import com.videobrief.common.exception.BizException;
import io.minio.*;
import io.minio.http.Method;
import io.minio.messages.Item;
import jakarta.annotation.PostConstruct;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;

import java.io.InputStream;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

/**
 * MinIO 对象存储服务
 */
@Component
@Slf4j
@RequiredArgsConstructor
public class MinioService {

    private final MinioProperties minioProperties;
    private final MinioClient minioClient;

    /**
     * 初始化 Bucket
     */
    @PostConstruct
    public void init() {
        try {
            String bucket = minioProperties.getBucket();
            boolean exists = minioClient.bucketExists(BucketExistsArgs.builder().bucket(bucket).build());
            if (!exists) {
                minioClient.makeBucket(MakeBucketArgs.builder().bucket(bucket).build());
                log.info("MinIO bucket created: {}", bucket);
            }
        } catch (Exception e) {
            log.error("MinIO bucket init failed", e);
        }
    }

    /**
     * 上传文件
     *
     * @param objectKey   对象 key
     * @param inputStream 输入流
     * @param size        文件大小
     * @param contentType MIME 类型
     */
    public void upload(String objectKey, InputStream inputStream, long size, String contentType) {
        try {
            minioClient.putObject(
                    PutObjectArgs.builder()
                            .bucket(minioProperties.getBucket())
                            .object(objectKey)
                            .stream(inputStream, size, -1)
                            .contentType(StrUtil.blankToDefault(contentType, "application/octet-stream"))
                            .build()
            );
            log.debug("MinIO upload success: bucket={}, object={}, size={}", minioProperties.getBucket(), objectKey, size);
        } catch (Exception e) {
            log.error("MinIO upload failed: object={}", objectKey, e);
            throw new BizException("文件上传失败，请稍后重试");
        }
    }

    /**
     * 下载文件
     *
     * @param objectKey 对象 key
     * @return 输入流（调用方负责关闭）
     */
    public InputStream download(String objectKey) {
        try {
            return minioClient.getObject(
                    GetObjectArgs.builder()
                            .bucket(minioProperties.getBucket())
                            .object(objectKey)
                            .build()
            );
        } catch (Exception e) {
            log.error("MinIO download failed: object={}", objectKey, e);
            throw new BizException("文件下载失败，请稍后重试");
        }
    }

    /**
     * 删除文件
     *
     * @param objectKey 对象 key
     */
    public void delete(String objectKey) {
        try {
            minioClient.removeObject(
                    RemoveObjectArgs.builder()
                            .bucket(minioProperties.getBucket())
                            .object(objectKey)
                            .build()
            );
            log.debug("MinIO delete success: object={}", objectKey);
        } catch (Exception e) {
            log.warn("MinIO delete failed (non-fatal): object={}", objectKey, e);
        }
    }

    public void deleteStrict(String objectKey) {
        try {
            minioClient.removeObject(RemoveObjectArgs.builder()
                    .bucket(minioProperties.getBucket())
                    .object(objectKey)
                    .build());
        } catch (Exception e) {
            throw new IllegalStateException("MinIO orphan cleanup failed for " + objectKey, e);
        }
    }

    public List<StoredObject> list(String prefix) {
        return list(prefix, 1000);
    }

    public List<StoredObject> list(String prefix, int pageSize) {
        try {
            List<StoredObject> objects = new ArrayList<>();
            Iterable<Result<Item>> results = minioClient.listObjects(ListObjectsArgs.builder()
                    .bucket(minioProperties.getBucket())
                    .prefix(prefix)
                    .maxKeys(Math.min(1000, Math.max(1, pageSize)))
                    .recursive(true)
                    .build());
            for (Result<Item> result : results) {
                Item item = result.get();
                if (!item.isDir()) {
                    objects.add(new StoredObject(item.objectName(), item.lastModified().toInstant()));
                }
            }
            return objects;
        } catch (Exception e) {
            throw new IllegalStateException("MinIO orphan listing failed for prefix " + prefix, e);
        }
    }

    public void copy(String sourceObjectKey, String destinationObjectKey) {
        try {
            minioClient.copyObject(CopyObjectArgs.builder()
                    .bucket(minioProperties.getBucket())
                    .object(destinationObjectKey)
                    .source(CopySource.builder()
                            .bucket(minioProperties.getBucket())
                            .object(sourceObjectKey)
                            .build())
                    .build());
        } catch (Exception e) {
            log.error("MinIO copy failed: source={}, destination={}", sourceObjectKey,
                    destinationObjectKey, e);
            throw new BizException("文件提交失败，请稍后重试");
        }
    }

    /**
     * 获取预签名 URL
     *
     * @param objectKey 对象 key
     * @param expireMin 过期分钟
     * @return 预签名 URL
     */
    public String presignedUrl(String objectKey, int expireMin) {
        try {
            return minioClient.getPresignedObjectUrl(
                    GetPresignedObjectUrlArgs.builder()
                            .bucket(minioProperties.getBucket())
                            .object(objectKey)
                            .method(Method.GET)
                            .expiry(expireMin, TimeUnit.MINUTES)
                            .build()
            );
        } catch (Exception e) {
            log.error("MinIO presigned URL failed: object={}", objectKey, e);
            throw new BizException("获取文件访问链接失败");
        }
    }

    /**
     * 检查对象是否存在
     */
    public boolean exists(String objectKey) {
        try {
            minioClient.statObject(
                    StatObjectArgs.builder()
                            .bucket(minioProperties.getBucket())
                            .object(objectKey)
                            .build()
            );
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    public record StoredObject(String objectKey, Instant lastModified) {
    }
}
