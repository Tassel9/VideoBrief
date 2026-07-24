package com.videobrief.api.config;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.R;
import com.videobrief.service.config.UploadCapacityCoordinator;
import com.videobrief.service.config.UploadStorageProperties;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import lombok.RequiredArgsConstructor;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;

@Component
@RequiredArgsConstructor
public class UploadReservationFilter extends OncePerRequestFilter {
    private final UploadStorageProperties properties;
    private final ObjectMapper objectMapper;
    private final UploadCapacityCoordinator capacityCoordinator;

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        return !"POST".equalsIgnoreCase(request.getMethod())
                || !"/api/videos/upload".equals(request.getRequestURI());
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain filterChain) throws ServletException, IOException {
        long length = request.getContentLengthLong();
        if (length < 0) {
            fail(response, 411, "上传请求必须提供 Content-Length");
            return;
        }
        long maximumRequest = properties.getMaxFileSize() + 2L * 1024 * 1024;
        if (length > maximumRequest) {
            fail(response, 400, "上传请求超过最大限制");
            return;
        }
        long requiredDiskBytes;
        try {
            requiredDiskBytes = Math.multiplyExact(length, 2L);
        } catch (ArithmeticException e) {
            fail(response, 507, "上传临时空间不足");
            return;
        }
        UploadCapacityCoordinator.Reservation reservation =
                capacityCoordinator.acquire(length, requiredDiskBytes);
        if (!reservation.acquired()) {
            failReservation(response, reservation.outcome());
            return;
        }
        try (reservation) {
            filterChain.doFilter(request, response);
        }
    }

    private void failReservation(HttpServletResponse response, UploadCapacityCoordinator.Outcome outcome)
            throws IOException {
        switch (outcome) {
            case TOO_MANY -> fail(response, 429, "当前上传任务过多，请稍后重试");
            case INSUFFICIENT_CAPACITY -> fail(response, 507, "上传临时空间配额不足");
            case INSUFFICIENT_DISK -> fail(response, 507, "上传临时空间不足");
            default -> fail(response, 503, "上传容量协调服务不可用");
        }
    }

    private void fail(HttpServletResponse response, int status, String message) throws IOException {
        response.setStatus(status);
        response.setCharacterEncoding("UTF-8");
        response.setContentType(MediaType.APPLICATION_JSON_VALUE);
        objectMapper.writeValue(response.getWriter(), R.fail(status, message));
    }
}
