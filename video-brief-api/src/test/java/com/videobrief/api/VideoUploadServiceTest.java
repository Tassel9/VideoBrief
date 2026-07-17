package com.videobrief.api;

import com.videobrief.model.dto.VideoUploadDTO;
import com.videobrief.model.entity.FileObject;
import com.videobrief.model.entity.UserVideo;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.model.vo.UploadResultVO;
import com.videobrief.model.vo.VideoVO;
import com.videobrief.service.VideoUploadService;
import com.videobrief.service.mapper.FileObjectMapper;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.test.context.ActiveProfiles;

import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.List;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/**
 * 视频上传服务测试
 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.NONE)
@ActiveProfiles("test")
@DisplayName("视频上传服务测试")
class VideoUploadServiceTest {

    @Autowired
    private VideoUploadService videoUploadService;

    @Autowired
    private FileObjectMapper fileObjectMapper;

    @Autowired
    private UserVideoMapper userVideoMapper;

    @Autowired
    private VideoAnalysisTaskMapper taskMapper;

    @MockBean
    private com.videobrief.service.config.MinioService minioService;

    @MockBean
    private com.videobrief.service.config.VideoMediaValidator mediaValidator;

    @MockBean
    private org.redisson.api.RedissonClient redissonClient;

    @MockBean
    private org.redisson.api.RLock rLock;

    @MockBean
    private org.springframework.amqp.rabbit.core.RabbitTemplate rabbitTemplate;

    @MockBean
    private com.videobrief.service.ChunkUploadService chunkUploadService;

    @MockBean
    private com.videobrief.service.VideoContentService videoContentService;

    @MockBean
    private org.springframework.data.redis.core.StringRedisTemplate stringRedisTemplate;

    private static final Long TEST_USER_ID = 1L;
    private static final String TEST_MD5 = "0f343b0931126a20f133d67c2b018a3b";

    @BeforeEach
    void setUp() throws InterruptedException {
        // Mock MinIO 上传为无操作
        doNothing().when(minioService).upload(anyString(), any(InputStream.class), anyLong(), anyString());
        doNothing().when(minioService).copy(anyString(), anyString());
        doNothing().when(minioService).delete(anyString());
        doNothing().when(mediaValidator).validate(any());

        // Mock Redisson 锁 — 模拟获取锁成功
        when(rLock.tryLock(anyLong(), any())).thenReturn(true);
        when(rLock.isHeldByCurrentThread()).thenReturn(true);
        when(redissonClient.getLock(anyString())).thenReturn(rLock);

        // 清理测试数据
        taskMapper.delete(null);
        userVideoMapper.delete(null);
        fileObjectMapper.delete(null);
    }

    @Test
    @DisplayName("首次上传应创建 file_object、user_video 和 task")
    void shouldCreateAllRecordsOnFirstUpload() {
        VideoUploadDTO dto = buildDto(TEST_MD5, "test.mp4", 1024L);
        ByteArrayInputStream inputStream = new ByteArrayInputStream(new byte[1024]);

        UploadResultVO result = videoUploadService.createOrReuseVideo(TEST_USER_ID, dto, inputStream);

        assertNotNull(result);
        assertNotNull(result.getUserVideoId());
        assertNotNull(result.getFileId());
        assertNotNull(result.getTaskId());
        assertFalse(result.getReused());
        assertEquals(TEST_MD5, result.getFileMd5());
        assertEquals("WAITING", result.getStatus());

        // 验证数据库
        FileObject fileObject = fileObjectMapper.selectByMd5(TEST_MD5);
        assertNotNull(fileObject);
        assertEquals("test.mp4", fileObject.getFileName());

        UserVideo userVideo = userVideoMapper.selectById(result.getUserVideoId());
        assertNotNull(userVideo);
        assertEquals(TEST_USER_ID, userVideo.getUserId());

        VideoAnalysisTask task = taskMapper.selectByFileId(result.getFileId());
        assertNotNull(task);
        assertEquals("WAITING", task.getStatus());
    }

    @Test
    @DisplayName("同一用户重复上传相同 MD5 不复用")
    void shouldNotDuplicateForSameUserAndMd5() {
        // 第一次上传
        VideoUploadDTO dto = buildDto(TEST_MD5, "test.mp4", 1024L);
        ByteArrayInputStream inputStream1 = new ByteArrayInputStream(new byte[1024]);
        UploadResultVO result1 = videoUploadService.createOrReuseVideo(TEST_USER_ID, dto, inputStream1);

        // 第二次上传（同 MD5、同用户）
        ByteArrayInputStream inputStream2 = new ByteArrayInputStream(new byte[1024]);
        UploadResultVO result2 = videoUploadService.createOrReuseVideo(TEST_USER_ID, dto, inputStream2);

        // user_video 不重复创建（幂等）
        assertEquals(result1.getUserVideoId(), result2.getUserVideoId());
        assertTrue(result2.getReused());

        // file_object 只有一个
        long fileCount = fileObjectMapper.selectCount(null);
        assertEquals(1L, fileCount);
    }

    @Test
    @DisplayName("不同用户上传相同 MD5 只新增 user_video")
    void shouldOnlyCreateUserVideoForDifferentUsers() {
        // 用户1上传
        VideoUploadDTO dto = buildDto(TEST_MD5, "test.mp4", 1024L);
        ByteArrayInputStream inputStream1 = new ByteArrayInputStream(new byte[1024]);
        UploadResultVO result1 = videoUploadService.createOrReuseVideo(1L, dto, inputStream1);

        // 用户2上传相同 MD5
        ByteArrayInputStream inputStream2 = new ByteArrayInputStream(new byte[1024]);
        UploadResultVO result2 = videoUploadService.createOrReuseVideo(2L, dto, inputStream2);

        // 只有一个 file_object
        long fileCount = fileObjectMapper.selectCount(null);
        assertEquals(1L, fileCount);

        // 两个 user_video
        long userVideoCount = userVideoMapper.selectCount(null);
        assertEquals(2L, userVideoCount);

        // 只有一个 task（因为同一个 file）
        long taskCount = taskMapper.selectCount(null);
        assertEquals(1L, taskCount);

        // 不同用户各自的 user_video
        assertNotEquals(result1.getUserVideoId(), result2.getUserVideoId());
        assertEquals(result1.getFileId(), result2.getFileId());
    }

    @Test
    @DisplayName("非法文件后缀应抛出异常")
    void shouldThrowExceptionForInvalidExtension() {
        VideoUploadDTO dto = buildDto(TEST_MD5, "test.exe", 1024L);
        ByteArrayInputStream inputStream = new ByteArrayInputStream(new byte[1024]);

        assertThrows(Exception.class, () ->
                videoUploadService.createOrReuseVideo(TEST_USER_ID, dto, inputStream));
    }

    @Test
    @DisplayName("超大文件应抛出异常")
    void shouldThrowExceptionForOversizedFile() {
        VideoUploadDTO dto = buildDto("a" + TEST_MD5.substring(1), "test.mp4", 3L * 1024 * 1024 * 1024); // 3GB
        ByteArrayInputStream inputStream = new ByteArrayInputStream(new byte[1024]);

        assertThrows(Exception.class, () ->
                videoUploadService.createOrReuseVideo(TEST_USER_ID, dto, inputStream));
    }

    @Test
    @DisplayName("查询视频列表应返回用户视频")
    void shouldListUserVideos() {
        // 上传两个视频
        VideoUploadDTO dto1 = buildDto(TEST_MD5, "video1.mp4", 100L);
        VideoUploadDTO dto2 = buildDto("b" + TEST_MD5.substring(1), "video2.mp4", 200L);

        videoUploadService.createOrReuseVideo(TEST_USER_ID, dto1,
                new ByteArrayInputStream(new byte[100]));
        videoUploadService.createOrReuseVideo(TEST_USER_ID, dto2,
                new ByteArrayInputStream(new byte[200]));

        List<VideoVO> videos = videoUploadService.listVideos(TEST_USER_ID, 1, 10, null);
        assertEquals(2, videos.size());
        // 按时间倒序，最近的在前面
        assertEquals("video2.mp4", videos.get(0).getFileName());
        assertEquals("video1.mp4", videos.get(1).getFileName());
    }

    @Test
    @DisplayName("获取视频详情应校验权限")
    void shouldGetVideoDetail() {
        VideoUploadDTO dto = buildDto(TEST_MD5, "detail.mp4", 500L);
        UploadResultVO result = videoUploadService.createOrReuseVideo(TEST_USER_ID, dto,
                new ByteArrayInputStream(new byte[500]));

        VideoVO detail = videoUploadService.getVideoDetail(TEST_USER_ID, result.getUserVideoId());
        assertNotNull(detail);
        assertEquals("detail.mp4", detail.getFileName());
        assertEquals(dto.getFileMd5(), detail.getFileMd5());
    }

    @Test
    @DisplayName("越权访问视频详情应抛出异常")
    void shouldDenyUnauthorizedAccess() {
        VideoUploadDTO dto = buildDto(TEST_MD5, "private.mp4", 500L);
        UploadResultVO result = videoUploadService.createOrReuseVideo(TEST_USER_ID, dto,
                new ByteArrayInputStream(new byte[500]));

        // 用户2尝试访问用户1的视频
        assertThrows(Exception.class, () ->
                videoUploadService.getVideoDetail(2L, result.getUserVideoId()));
    }

    @Test
    @DisplayName("关键词搜索视频")
    void shouldSearchByKeyword() {
        VideoUploadDTO dto1 = buildDto(TEST_MD5, "meeting-2024.mp4", 100L);
        VideoUploadDTO dto2 = buildDto("c" + TEST_MD5.substring(1), "lecture-java.mp4", 200L);

        videoUploadService.createOrReuseVideo(TEST_USER_ID, dto1,
                new ByteArrayInputStream(new byte[100]));
        videoUploadService.createOrReuseVideo(TEST_USER_ID, dto2,
                new ByteArrayInputStream(new byte[200]));

        // 搜索 "java"
        List<VideoVO> results = videoUploadService.listVideos(TEST_USER_ID, 1, 10, "java");
        assertEquals(1, results.size());
        assertEquals("lecture-java.mp4", results.get(0).getFileName());
    }

    private VideoUploadDTO buildDto(String md5, String fileName, long fileSize) {
        VideoUploadDTO dto = new VideoUploadDTO();
        dto.setFileMd5(fileSize <= 1024 * 1024 ? md5OfZeros((int) fileSize) : md5);
        dto.setFileName(fileName);
        dto.setFileSize(fileSize);
        dto.setContentType("video/mp4");
        return dto;
    }

    @Test
    @DisplayName("客户端 MD5 与真实内容不一致时必须拒绝")
    void shouldRejectWrongContentMd5() {
        VideoUploadDTO dto = buildDto(TEST_MD5, "wrong.mp4", 32L);
        dto.setFileMd5(TEST_MD5);

        assertThrows(Exception.class, () -> videoUploadService.createOrReuseVideo(
                TEST_USER_ID, dto, new ByteArrayInputStream(new byte[32])));

        assertEquals(0, fileObjectMapper.selectCount(null));
    }

    private String md5OfZeros(int size) {
        try {
            MessageDigest digest = MessageDigest.getInstance("MD5");
            digest.update(new byte[size]);
            return HexFormat.of().formatHex(digest.digest());
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }
}
