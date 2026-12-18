package com.example.server.dto;

public record TaskEvent(TaskStatus.State state, String result, String message, TaskStage stage, String taskId) {

    public TaskEvent(TaskStatus.State state, String result, String message, TaskStage stage) {
        this(state, result, message, stage, null);
    }

    public static TaskEvent of(TaskStatus status, TaskStage stage) {
        return new TaskEvent(status.state(), status.result(), status.message(), stage, status.taskId());
    }

    public boolean terminal() {
        return state == TaskStatus.State.COMPLETED || state == TaskStatus.State.FAILED;
    }
}
