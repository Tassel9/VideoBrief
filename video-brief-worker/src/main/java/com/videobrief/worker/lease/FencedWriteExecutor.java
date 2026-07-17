package com.videobrief.worker.lease;

import com.videobrief.service.mapper.AgentRunMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.function.Supplier;

@Component
@RequiredArgsConstructor
public class FencedWriteExecutor {
    private final VideoAnalysisTaskMapper taskMapper;
    private final AgentRunMapper runMapper;
    private final TransactionTemplate transactionTemplate;

    public void write(LeaseToken token, Runnable write) {
        write(token, () -> {
            write.run();
            return null;
        });
    }

    public <T> T write(LeaseToken token, Supplier<T> write) {
        token.ensureOwned();
        return transactionTemplate.execute(status -> {
            boolean owned = token.scope() == LeaseToken.Scope.PARSE
                    ? taskMapper.lockOwnedLease(token.id(), token.owner(), token.version()) != null
                    : runMapper.lockOwnedLease(token.id(), token.owner(), token.version()) != null;
            if (!owned) {
                token.markLost();
                throw new LeaseLostException(token.scope() + " fenced write rejected: id=" + token.id());
            }
            token.ensureOwned();
            return write.get();
        });
    }
}
