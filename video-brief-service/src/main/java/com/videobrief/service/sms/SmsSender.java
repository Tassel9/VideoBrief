package com.videobrief.service.sms;

public interface SmsSender {
    Delivery send(String phone);

    record Delivery(String code, boolean exposeCode) { }
}
