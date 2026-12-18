package com.example.server.utils;

import com.tencentcloudapi.asr.v20190614.AsrClient;
import com.tencentcloudapi.asr.v20190614.models.CreateRecTaskRequest;
import com.tencentcloudapi.asr.v20190614.models.CreateRecTaskResponse;
import com.tencentcloudapi.asr.v20190614.models.DescribeTaskStatusRequest;
import com.tencentcloudapi.asr.v20190614.models.DescribeTaskStatusResponse;
import com.tencentcloudapi.common.Credential;
import com.tencentcloudapi.common.profile.ClientProfile;
import com.tencentcloudapi.common.profile.HttpProfile;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.io.File;
import java.nio.file.Files;
import java.util.Base64;

@Component
public class TencentAsrUtils {

    private static final long MAX_BASE64_AUDIO_BYTES = 5L * 1024 * 1024;

    @Value("${ai.tencent.secret-id}")
    private String secretId;

    @Value("${ai.tencent.secret-key}")
    private String secretKey;

    @Value("${ai.tencent.region:ap-guangzhou}")
    private String region;

    @Value("${ai.tencent.asr.engine-model-type:16k_zh}")
    private String engineModelType;

    @Value("${ai.tencent.asr.poll-interval-ms:3000}")
    private long pollIntervalMs;

    @Value("${ai.tencent.asr.max-wait-seconds:600}")
    private long maxWaitSeconds;

    public String audioToText(String filePath) {
        File audioFile = new File(filePath);
        if (!audioFile.exists()) return "❌ 错误：找不到音频文件";
        if (audioFile.length() > MAX_BASE64_AUDIO_BYTES) {
            return "❌ 音频文件超过腾讯云 Base64 识别 5MB 限制，请缩短视频或接入 COS 公网 URL 模式";
        }
        if (isBlank(secretId) || isBlank(secretKey)) {
            return "❌ 腾讯云 ASR 密钥未配置";
        }

        try {
            AsrClient client = createClient();
            String audioBase64 = Base64.getEncoder().encodeToString(Files.readAllBytes(audioFile.toPath()));

            CreateRecTaskRequest request = new CreateRecTaskRequest();
            request.setEngineModelType(engineModelType);
            request.setChannelNum(1L);
            request.setResTextFormat(0L);
            request.setSourceType(1L);
            request.setData(audioBase64);
            request.setDataLen(audioFile.length());

            CreateRecTaskResponse response = client.CreateRecTask(request);
            Long taskId = response.getData().getTaskId();
            if (taskId == null) return "❌ 腾讯云 ASR 未返回任务 ID";

            return waitForResult(client, taskId);
        } catch (Exception e) {
            e.printStackTrace();
            return "❌ 腾讯云 ASR 调用失败: " + e.getMessage();
        }
    }

    private AsrClient createClient() {
        Credential credential = new Credential(secretId, secretKey);
        HttpProfile httpProfile = new HttpProfile();
        httpProfile.setEndpoint("asr.tencentcloudapi.com");
        ClientProfile clientProfile = new ClientProfile();
        clientProfile.setHttpProfile(httpProfile);
        return new AsrClient(credential, region, clientProfile);
    }

    private String waitForResult(AsrClient client, Long taskId) throws Exception {
        long deadline = System.currentTimeMillis() + maxWaitSeconds * 1000L;

        while (System.currentTimeMillis() < deadline) {
            DescribeTaskStatusRequest request = new DescribeTaskStatusRequest();
            request.setTaskId(taskId);
            DescribeTaskStatusResponse response = client.DescribeTaskStatus(request);

            if (response.getData() == null) {
                Thread.sleep(pollIntervalMs);
                continue;
            }

            Long status = response.getData().getStatus();
            if (status != null && status == 2L) {
                return cleanTranscript(response.getData().getResult());
            }
            if (status != null && status == 3L) {
                String message = response.getData().getErrorMsg();
                return "❌ 腾讯云 ASR 识别失败: " + (message == null ? "未知错误" : message);
            }

            Thread.sleep(pollIntervalMs);
        }

        return "❌ 腾讯云 ASR 识别超时";
    }

    private String cleanTranscript(String result) {
        if (result == null || result.isBlank()) return "❌ 腾讯云 ASR 未返回识别文本";
        return result
                .replaceAll("\\[\\d+:\\d+\\.\\d+,\\d+:\\d+\\.\\d+]\\s*", "")
                .trim();
    }

    private boolean isBlank(String value) {
        return value == null || value.isBlank();
    }
}
