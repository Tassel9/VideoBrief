package com.videobrief.service;

public interface QueuePressureProbe {
    QueueDepth probe();

    record QueueDepth(long parseReady, long parseUnacked,
                      long agentReady, long agentUnacked, boolean available) {
        public long parseReadyAndUnacked() {
            return parseReady + parseUnacked;
        }

        public long agentReadyAndUnacked() {
            return agentReady + agentUnacked;
        }

        public static QueueDepth unavailable() {
            return new QueueDepth(0, 0, 0, 0, false);
        }
    }
}
