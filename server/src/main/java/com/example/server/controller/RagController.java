package com.example.server.controller;

import com.example.server.dto.rag.RagChatRequest;
import com.example.server.dto.rag.RagIndexRequest;
import com.example.server.service.rag.RagBusinessException;
import com.example.server.service.rag.RagIndexService;
import com.example.server.service.rag.RagService;
import com.example.server.service.AuthService;
import com.example.server.service.MediaWorkQuota;
import com.example.server.service.ModelPriorityLimiter;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.HashMap;
import java.util.Map;

@RestController
@RequestMapping("/rag")
public class RagController {

    private final RagService ragService;
    private final RagIndexService ragIndexService;
    private final MediaWorkQuota mediaWorkQuota;

    public RagController(RagService ragService, RagIndexService ragIndexService, MediaWorkQuota mediaWorkQuota) {
        this.ragService = ragService;
        this.ragIndexService = ragIndexService;
        this.mediaWorkQuota = mediaWorkQuota;
    }

    @PostMapping("/chat")
    public ResponseEntity<Map<String, Object>> chat(@RequestBody RagChatRequest request,
            @RequestAttribute(AuthService.REQUEST_USER_ID) Long userId) {
        try {
            if (request == null) throw new RagBusinessException(400, "请求体不能为空");
            request.setUserId(userId);
            return ResponseEntity.ok(success(ModelPriorityLimiter.interactive(() -> ragService.chat(request))));
        } catch (ModelPriorityLimiter.Limited limited) {
            var status = limited.errorCode().httpStatus();
            return ResponseEntity.status(status).body(error(status.value(), limited.getMessage(), null));
        } catch (RagBusinessException e) {
            return ResponseEntity.status(e.getHttpStatus()).body(error(e));
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(500).body(error(500, "RAG 问答失败，请稍后重试", null));
        }
    }

    @PostMapping("/index")
    public ResponseEntity<Map<String, Object>> index(@RequestBody RagIndexRequest request,
            @RequestAttribute(AuthService.REQUEST_USER_ID) Long userId) {
        mediaWorkQuota.require(userId);
        try {
            if (request == null || request.getMediaId() == null) {
                throw new RagBusinessException(400, "mediaId 不能为空");
            }
            boolean force = Boolean.TRUE.equals(request.getForce());
            return ResponseEntity.ok(success(ragIndexService.indexMediaForUser(request.getMediaId(), userId, force)));
        } catch (RagBusinessException e) {
            return ResponseEntity.status(e.getHttpStatus()).body(error(e));
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(500).body(error(500, "RAG 索引失败，请稍后重试", null));
        }
    }

    @GetMapping("/status")
    public ResponseEntity<Map<String, Object>> status(@RequestParam Long mediaId,
            @RequestAttribute(AuthService.REQUEST_USER_ID) Long userId) {
        try {
            return ResponseEntity.ok(success(ragIndexService.status(mediaId, userId)));
        } catch (RagBusinessException e) {
            return ResponseEntity.status(e.getHttpStatus()).body(error(e));
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(500).body(error(500, "RAG 状态查询失败，请稍后重试", null));
        }
    }

    private Map<String, Object> success(Object data) {
        Map<String, Object> result = new HashMap<>();
        result.put("code", 200);
        result.put("message", "ok");
        result.put("data", data);
        return result;
    }

    private Map<String, Object> error(RagBusinessException e) {
        return error(e.getHttpStatus(), e.getMessage(), e.getRagStatus());
    }

    private Map<String, Object> error(int code, String message, String ragStatus) {
        Map<String, Object> result = new HashMap<>();
        result.put("code", code);
        result.put("message", message);
        if (ragStatus != null) {
            Map<String, Object> data = new HashMap<>();
            data.put("ragIndexStatus", ragStatus);
            result.put("data", data);
        }
        return result;
    }
}
