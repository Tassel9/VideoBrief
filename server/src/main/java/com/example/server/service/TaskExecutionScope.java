package com.example.server.service;

import com.example.server.mapper.AnalysisTaskMapper;
import org.springframework.transaction.support.TransactionSynchronizationManager;

/** The synchronous orchestrator owns task writes; provider threads only return data. */
public final class TaskExecutionScope implements AutoCloseable {
    private static final ThreadLocal<TaskExecutionScope> CURRENT = new ThreadLocal<>();
    private final TaskExecutionScope previous;
    private final AnalysisTaskMapper mapper;
    private final String id;
    private final long version;
    private boolean modelProgress;

    TaskExecutionScope(AnalysisTaskMapper mapper, String id, long version) {
        this.mapper = mapper;
        this.id = id;
        this.version = version;
        previous = CURRENT.get();
        CURRENT.set(this);
    }

    public static boolean isBound() {
        return CURRENT.get() != null;
    }

    static String currentTaskId() {
        return java.util.Objects.requireNonNull(CURRENT.get(), "当前线程缺少任务执行归属").id;
    }

    public static boolean startingModelWork() {
        TaskExecutionScope owner = CURRENT.get();
        return owner != null && !owner.modelProgress;
    }

    public static void markModelProgress() {
        TaskExecutionScope owner = CURRENT.get();
        if (owner != null) owner.modelProgress = true;
    }

    public static void guardWrite() {
        TaskExecutionScope owner = CURRENT.get();
        if (owner != null) lock(owner.mapper, owner.id, owner.version);
    }

    /** Capture on the consumer thread and check just before starting external work. */
    public static Runnable externalWorkGuard() {
        TaskExecutionScope owner = CURRENT.get();
        if (owner == null) return () -> {};
        return () -> {
            if (owner.mapper.currentExecution(owner.id, owner.version) != 1)
                throw new IllegalStateException("任务执行版本已失效: " + owner.id + "/" + owner.version);
        };
    }

    static void lock(AnalysisTaskMapper mapper, String id, long version) {
        if (!TransactionSynchronizationManager.isActualTransactionActive())
            throw new IllegalStateException("执行版本校验必须与业务写入处于同一事务");
        if (mapper.lockExecution(id, version) == null)
            throw new IllegalStateException("任务执行版本已失效: " + id + "/" + version);
    }

    @Override
    public void close() {
        if (previous == null) CURRENT.remove();
        else CURRENT.set(previous);
    }
}
