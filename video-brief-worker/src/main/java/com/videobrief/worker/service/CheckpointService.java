package com.videobrief.worker.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.utils.HashUtils;
import com.videobrief.model.entity.AnalysisCheckpoint;
import com.videobrief.service.mapper.AnalysisCheckpointMapper;
import com.videobrief.worker.lease.FencedWriteExecutor;
import com.videobrief.worker.lease.LeaseToken;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;

import java.time.LocalDateTime;
import java.util.Optional;

@Service
@RequiredArgsConstructor
public class CheckpointService {
    private final AnalysisCheckpointMapper mapper;
    private final ObjectMapper objectMapper;
    @Autowired(required = false)
    private FencedWriteExecutor fencedWriteExecutor;

    public <T> Optional<T> load(String scopeType, Long scopeId, String stageKey,
                                String itemKey, String inputHash, Class<T> type) {
        return loadJson(scopeType, scopeId, stageKey, itemKey, inputHash)
                .map(json -> read(json, type));
    }

    public <T> Optional<T> load(String scopeType, Long scopeId, String stageKey,
                                String itemKey, String inputHash, TypeReference<T> type) {
        return loadJson(scopeType, scopeId, stageKey, itemKey, inputHash)
                .map(json -> read(json, type));
    }

    public void save(String scopeType, Long scopeId, String stageKey,
                     String itemKey, String inputHash, Object output) {
        saveInternal(scopeType, scopeId, stageKey, itemKey, inputHash, output);
    }

    public void save(LeaseToken token, String scopeType, Long scopeId, String stageKey,
                     String itemKey, String inputHash, Object output) {
        if (fencedWriteExecutor == null) {
            throw new IllegalStateException("FencedWriteExecutor is required for leased checkpoint writes");
        }
        fencedWriteExecutor.write(token,
                () -> saveInternal(scopeType, scopeId, stageKey, itemKey, inputHash, output));
    }

    private void saveInternal(String scopeType, Long scopeId, String stageKey,
                              String itemKey, String inputHash, Object output) {
        String json = write(output);
        AnalysisCheckpoint checkpoint = new AnalysisCheckpoint();
        checkpoint.setScopeType(scopeType);
        checkpoint.setScopeId(scopeId);
        checkpoint.setStageKey(stageKey);
        checkpoint.setItemKey(normalize(itemKey));
        checkpoint.setInputHash(inputHash);
        checkpoint.setStatus("SUCCESS");
        checkpoint.setOutputJson(json);
        checkpoint.setOutputHash(HashUtils.sha256(json));
        checkpoint.setVersion(1);
        checkpoint.setGmtCreate(LocalDateTime.now());
        checkpoint.setGmtModified(LocalDateTime.now());
        try {
            mapper.insert(checkpoint);
        } catch (DuplicateKeyException ignored) {
            // A concurrent delivery completed the same deterministic stage first.
        }
    }

    private Optional<String> loadJson(String scopeType, Long scopeId, String stageKey,
                                      String itemKey, String inputHash) {
        AnalysisCheckpoint checkpoint = mapper.selectSuccessful(scopeType, scopeId, stageKey,
                normalize(itemKey), inputHash);
        return checkpoint == null || checkpoint.getOutputJson() == null
                ? Optional.empty() : Optional.of(checkpoint.getOutputJson());
    }

    private String normalize(String value) {
        return value == null ? "" : value;
    }

    private String write(Object value) {
        try {
            return objectMapper.writeValueAsString(value);
        } catch (Exception e) {
            throw new IllegalStateException("Checkpoint serialization failed", e);
        }
    }

    private <T> T read(String json, Class<T> type) {
        try {
            return objectMapper.readValue(json, type);
        } catch (Exception e) {
            throw new IllegalStateException("Checkpoint deserialization failed", e);
        }
    }

    private <T> T read(String json, TypeReference<T> type) {
        try {
            return objectMapper.readValue(json, type);
        } catch (Exception e) {
            throw new IllegalStateException("Checkpoint deserialization failed", e);
        }
    }
}
