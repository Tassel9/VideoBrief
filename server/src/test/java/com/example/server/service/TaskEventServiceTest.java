package com.example.server.service;

import com.example.server.dto.*;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

class TaskEventServiceTest {
    @Test
    void delayedTerminalEventFromOldTaskDoesNotCloseTheNewTaskStream() throws Exception {
        TaskEventService events = new TaskEventService(mock(StringRedisTemplate.class), new ObjectMapper());
        MockMvc mvc = MockMvcBuilders.standaloneSetup(new StreamController(events)).build();
        var opened = mvc.perform(get("/stream")).andExpect(request().asyncStarted()).andReturn();
        events.publishAnalysis(7L, "总结", AnalysisMode.GENERAL,
                TaskStatus.completed("old-result").withTaskId("old-task"), TaskStage.COMPLETED);
        events.publishAnalysis(7L, "总结", AnalysisMode.GENERAL,
                TaskStatus.completed("new-result").withTaskId("new-task"), TaskStage.COMPLETED);
        String body = mvc.perform(asyncDispatch(opened)).andExpect(status().isOk())
                .andReturn().getResponse().getContentAsString();
        assertFalse(body.contains("old-result"));
        assertTrue(body.contains("new-result"));
        assertTrue(body.contains("new-task"));
    }

    @RestController
    static class StreamController {
        private final TaskEventService events;
        StreamController(TaskEventService events) { this.events = events; }
        @GetMapping(value="/stream", produces=MediaType.TEXT_EVENT_STREAM_VALUE)
        SseEmitter stream() {
            return events.subscribe(7L, TaskEventService.ANALYSIS, "总结", AnalysisMode.GENERAL,
                    TaskStatus.of(TaskStatus.State.QUEUED, "排队中").withTaskId("new-task"), TaskStage.QUEUED);
        }
    }
}
