package com.videobrief.worker.lease;

import java.util.concurrent.atomic.AtomicBoolean;

public final class LeaseToken {
    public enum Scope { PARSE, AGENT }

    private final Scope scope;
    private final Long id;
    private final String owner;
    private final Integer version;
    private final AtomicBoolean lost = new AtomicBoolean(false);

    public LeaseToken(Scope scope, Long id, String owner, Integer version) {
        this.scope = scope;
        this.id = id;
        this.owner = owner;
        this.version = version;
    }

    public Scope scope() { return scope; }
    public Long id() { return id; }
    public String owner() { return owner; }
    public Integer version() { return version; }
    public boolean isLost() { return lost.get(); }
    public void markLost() { lost.set(true); }

    public void ensureOwned() {
        if (isLost() || Thread.currentThread().isInterrupted()) {
            markLost();
            throw new LeaseLostException(scope + " lease is no longer owned: id=" + id);
        }
    }
}
