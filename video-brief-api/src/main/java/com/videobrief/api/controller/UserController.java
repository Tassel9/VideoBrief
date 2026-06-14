package com.videobrief.api.controller;

import com.videobrief.common.R;
import com.videobrief.model.dto.LoginDTO;
import com.videobrief.model.dto.RegisterDTO;
import com.videobrief.model.entity.User;
import com.videobrief.service.UserService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.*;

import java.util.Map;

/**
 * 用户控制器
 */
@Tag(name = "用户模块")
@RestController
@RequestMapping("/api/user")
@RequiredArgsConstructor
public class UserController {

    private final UserService userService;

    @Operation(summary = "发送验证码")
    @PostMapping("/send-code")
    public R<Void> sendCode(@RequestParam String phone) {
        userService.sendCode(phone);
        return R.ok();
    }

    @Operation(summary = "用户注册")
    @PostMapping("/register")
    public R<User> register(@Valid @RequestBody RegisterDTO dto) {
        User user = userService.register(dto);
        user.setPassword(null);
        return R.ok("注册成功", user);
    }

    @Operation(summary = "用户登录")
    @PostMapping("/login")
    public R<Map<String, String>> login(@Valid @RequestBody LoginDTO dto) {
        Map<String, String> tokens = userService.login(dto);
        return R.ok(tokens);
    }

    @Operation(summary = "刷新 Token")
    @PostMapping("/refresh")
    public R<Map<String, String>> refreshToken(@RequestHeader("Authorization") String bearer) {
        String refreshToken = bearer.replace("Bearer ", "");
        String newAccessToken = userService.refreshToken(refreshToken);
        return R.ok(Map.of("accessToken", newAccessToken));
    }

    @Operation(summary = "获取当前用户信息")
    @GetMapping("/me")
    public R<User> me() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        Long userId = (Long) auth.getPrincipal();
        User user = userService.getById(userId);
        user.setPassword(null);
        return R.ok(user);
    }

    @Operation(summary = "更新个人信息")
    @PutMapping("/me")
    public R<Void> updateMe(@RequestParam(required = false) String nickname,
                            @RequestParam(required = false) String avatarUrl) {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        Long userId = (Long) auth.getPrincipal();
        userService.updateInfo(userId, nickname, avatarUrl);
        return R.ok();
    }
}
