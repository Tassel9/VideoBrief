package com.videobrief.worker.outbox;

import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.service.mapper.MessageOutboxMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.CommandLineRunner;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;

import java.time.LocalDateTime;

@Component
@Profile("maintenance")
@RequiredArgsConstructor
public class OutboxReplayRunner implements CommandLineRunner {
    private final MessageOutboxMapper mapper;

    @Value("${videobrief.outbox.replay-event-key:}")
    private String eventKey;

    @Override
    public void run(String... args) {
        if (eventKey == null || !eventKey.matches("^[a-f0-9]{64}$")) {
            throw new IllegalArgumentException("maintenance profile requires one complete replay event key");
        }
        MessageOutbox row = mapper.selectByEventKey(eventKey);
        if (row == null) throw new IllegalArgumentException("outbox event not found");
        if ("PENDING".equals(row.getStatus())) return;
        if ("SENDING".equals(row.getStatus()) && row.getLeaseExpiresAt() != null
                && row.getLeaseExpiresAt().isAfter(LocalDateTime.now())) {
            throw new IllegalStateException("outbox event is actively leased");
        }
        if (mapper.resetForReplay(eventKey) != 1) {
            throw new IllegalStateException("outbox replay CAS failed");
        }
    }
}
