package com.example.server.controller;

import com.example.server.config.*;
import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.service.*;
import com.example.server.service.rag.*;
import com.example.server.strategy.AiAnalysisStrategy;
import com.example.server.utils.MinioUtils;
import com.example.server.service.ModelPriorityLimiter;
import com.example.server.service.MediaWorkQuota;
import com.example.server.exception.BusinessException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.junit.jupiter.api.Test;
import org.redisson.api.RedissonClient;
import org.springframework.context.annotation.*;
import org.springframework.mock.web.MockServletContext;
import org.springframework.http.MediaType;
import org.springframework.test.context.support.TestPropertySourceUtils;
import org.springframework.test.web.servlet.*;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.context.support.AnnotationConfigWebApplicationContext;
import org.springframework.web.servlet.config.annotation.EnableWebMvc;
import org.springframework.web.bind.annotation.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

class EndpointSecurityTest {
    @Configuration
    @EnableWebMvc
    @Import({WebConfig.class,AuthInterceptor.class,ApiExceptionHandler.class,DebugController.class,
            RagController.class,HealthController.class,MediaController.class,FutureEndpoint.class})
    static class Config {
        @Bean MediaWorkQuota mediaWorkQuota() { return mock(MediaWorkQuota.class); }
        @Bean AuthService auth() { return mock(AuthService.class); }
        @Bean ObjectMapper json() { return new ObjectMapper(); }
        @Bean MediaFileMapper mediaMapper() { return mock(MediaFileMapper.class); }
        @Bean(name="defaultAiStrategy") AiAnalysisStrategy strategy() { return mock(AiAnalysisStrategy.class); }
        @Bean TranscriptionTaskService transcription() { return mock(TranscriptionTaskService.class); }
        @Bean AnalysisDispatchService dispatch() { return mock(AnalysisDispatchService.class); }
        @Bean MediaListCacheService cache() { return mock(MediaListCacheService.class); }
        @Bean RocketMQTemplate mq() { return mock(RocketMQTemplate.class); }
        @Bean RedissonClient redisson() { return mock(RedissonClient.class); }
        @Bean RagService rag() { return mock(RagService.class); }
        @Bean RagIndexService index() { return mock(RagIndexService.class); }
        @Bean MediaService media() { return mock(MediaService.class); }
        @Bean MinioUtils minio() { return mock(MinioUtils.class); }
        @Bean ChunkUploadService chunks() { return mock(ChunkUploadService.class); }
        @Bean MediaIngestService ingest(MinioUtils minio,MediaService media) { return new MediaIngestService(minio,media); }
    }
    @RestController
    static class FutureEndpoint { @GetMapping("/future/private") String endpoint() { return "private"; } }
    record Environment(AnnotationConfigWebApplicationContext context,MockMvc mvc) implements AutoCloseable {
        <T> T bean(Class<T> type) { return context.getBean(type); }
        public void close() { context.close(); }
    }
    Environment open(boolean debugEnabled) {
        var context = new AnnotationConfigWebApplicationContext();
        context.setServletContext(new MockServletContext());
        TestPropertySourceUtils.addInlinedPropertiesToEnvironment(context,"app.debug.enabled="+debugEnabled);
        context.register(Config.class); context.refresh();
        AuthService auth = context.getBean(AuthService.class);
        when(auth.resolveUser(isNull())).thenThrow(new SecurityException("未登录"));
        when(auth.resolveUser(anyString())).thenThrow(new SecurityException("无效会话"));
        doReturn(8L).when(auth).resolveUser("Bearer user8");
        return new Environment(context,MockMvcBuilders.webAppContextSetup(context).build());
    }

    @Test void debugRoutesAreAbsentByDefault() throws Exception {
        try (var env=open(false)) {
            assertEquals(0,env.context().getBeansOfType(DebugController.class).size());
            env.mvc().perform(get("/debug/ai").param("id","123").header("Authorization","Bearer user8"))
                    .andExpect(status().isNotFound());
            verifyNoInteractions(env.bean(AnalysisDispatchService.class));
        }
    }
    @Test void legacyAndFutureEndpointsRejectAnonymousRequests() throws Exception {
        try (var env=open(true)) {
            var requests = new org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder[]{
                    get("/debug/ai").param("id","123").param("userId","7"),
                    get("/debug/transcribe").param("id","123").param("userId","7"),
                    get("/debug/download").param("id","123").param("userId","7"),
                    get("/rag/status").param("mediaId","123").param("userId","7"),
                    post("/rag/chat").contentType(MediaType.APPLICATION_JSON).content("{\"mediaId\":123,\"userId\":7,\"question\":\"总结\"}"),
                    post("/rag/index").contentType(MediaType.APPLICATION_JSON).content("{\"mediaId\":123,\"userId\":7}"),
                    get("/future/private")};
            for (var request:requests) env.mvc().perform(request).andExpect(status().isUnauthorized());
            verifyNoInteractions(env.bean(RagService.class),env.bean(RagIndexService.class),env.bean(TranscriptionTaskService.class));
        }
    }
    @Test void invalidTokenCannotUseRag() throws Exception {
        try (var env=open(true)) {
            env.mvc().perform(get("/rag/status").param("mediaId","123").header("Authorization","Bearer invalid"))
                    .andExpect(status().isUnauthorized());
        }
    }
    @Test void forgedQueryUserDoesNotAuthorizeDebugActions() throws Exception {
        try (var env=open(true)) {
            MediaFile media=new MediaFile();media.setId(123L);media.setUserId(7L);
            when(env.bean(MediaFileMapper.class).selectById(123L)).thenReturn(media);
            env.mvc().perform(get("/debug/transcribe").param("id","123").param("userId","7")
                    .header("Authorization","Bearer user8")).andExpect(status().isForbidden());
            verifyNoInteractions(env.bean(TranscriptionTaskService.class));
        }
    }
    @Test void ragChatUsesAuthenticatedUser() throws Exception {
        try (var env=open(true)) {
            doAnswer(i->{assertEquals(8L,((com.example.server.dto.rag.RagChatRequest)i.getArgument(0)).getUserId());
                throw new RagBusinessException(403,"无权访问");}).when(env.bean(RagService.class)).chat(any());
            env.mvc().perform(post("/rag/chat").header("Authorization","Bearer user8")
                    .contentType(MediaType.APPLICATION_JSON).content("{\"mediaId\":123,\"userId\":7,\"question\":\"总结\"}"))
                    .andExpect(status().isForbidden());
        }
    }
    @Test void ragIndexUsesSessionUser() throws Exception {
        try (var env=open(true)) {
            env.mvc().perform(post("/rag/index").header("Authorization","Bearer user8")
                    .contentType(MediaType.APPLICATION_JSON).content("{\"mediaId\":123,\"userId\":7,\"force\":true}"))
                    .andExpect(status().isOk());
            verify(env.bean(RagIndexService.class)).indexMediaForUser(123L,8L,true);
        }
    }
    @Test void ragStatusIgnoresQueryUser() throws Exception {
        try (var env=open(true)) {
            env.mvc().perform(get("/rag/status").param("mediaId","123").param("userId","7")
                    .header("Authorization","Bearer user8")).andExpect(status().isOk());
            verify(env.bean(RagIndexService.class)).status(123L,8L);
        }
    }
    @Test void ragCannotBypassModelQuota() throws Exception {
        try (var env=open(true)) {
            doThrow(new ModelPriorityLimiter.Limited())
                    .when(env.bean(RagService.class)).chat(any());
            env.mvc().perform(post("/rag/chat").header("Authorization","Bearer user8")
                    .contentType(MediaType.APPLICATION_JSON).content("{\"mediaId\":123,\"question\":\"总结\"}"))
                    .andExpect(status().isTooManyRequests());
        }
    }
    @Test void untrustedWebOriginDoesNotReceiveCorsAccess() throws Exception {
        try (var env=open(true)) {
            env.mvc().perform(options("/rag/status").header("Origin","https://untrusted.invalid")
                    .header("Access-Control-Request-Method","GET"))
                    .andExpect(status().isForbidden()).andExpect(header().doesNotExist("Access-Control-Allow-Origin"));
        }
    }
    @Test void healthRemainsPublic() throws Exception {
        try (var env=open(false)) { env.mvc().perform(get("/health")).andExpect(status().isOk()); }
    }
    @Test void arbitraryUrlImportIsDeniedBeforeAnyStorageOrMediaWork() throws Exception {
        try (var env=open(false)) {
            env.mvc().perform(post("/media/upload-url").param("url","http://127.0.0.1/private")
                    .header("Authorization","Bearer user8")).andExpect(status().isForbidden());
            verifyNoInteractions(env.bean(MinioUtils.class),env.bean(MediaService.class));
        }
    }
}
