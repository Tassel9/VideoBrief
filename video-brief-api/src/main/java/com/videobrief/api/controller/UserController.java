package com.videobrief.api.controller;

import com.videobrief.common.R;
import com.videobrief.model.dto.LoginDTO;
import com.videobrief.model.dto.RegisterDTO;
import com.videobrief.model.entity.User;
import com.videobrief.model.vo.TokenVO;
import com.videobrief.model.vo.UserVO;
import com.videobrief.model.vo.SendCodeVO;
import com.videobrief.service.UserService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import lombok.RequiredArgsConstructor;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.validation.annotation.Validated;
import org.springframework.web.bind.annotation.*;

/**
 * 用户控制器
 */
@Tag(name = "用户模块")
@Validated
@RestController
@RequestMapping("/api/user")
@RequiredArgsConstructor
public class UserController {

    private static final String BEARER_PREFIX = "Bearer ";

    private final UserService userService;

    @Operation(summary = "发送验证码")
    @PostMapping("/send-code")
    public R<SendCodeVO> sendCode(@Pattern(regexp = "^1[3-9]\\d{9}$", message = "手机号格式不正确")
                            @RequestParam String phone) {
        return R.ok(userService.sendCode(phone));
    }

    @Operation(summary = "用户注册")
    @PostMapping("/register")
    public R<UserVO> register(@Valid @RequestBody RegisterDTO dto) {
        User user = userService.register(dto);
        return R.ok("注册成功", UserVO.from(user));
    }

    @Operation(summary = "用户登录")
    @PostMapping("/login")
    public R<TokenVO> login(@Valid @RequestBody LoginDTO dto) {
        return R.ok(userService.login(dto));
    }

    @Operation(summary = "刷新 Token")
    @PostMapping("/refresh")
    public R<TokenVO> refreshToken(@RequestHeader("Authorization") String bearer) {
        String refreshToken = extractBearerToken(bearer);
        String newAccessToken = userService.refreshToken(refreshToken);
        return R.ok(TokenVO.accessOnly(newAccessToken));
    }

    @Operation(summary = "获取当前用户信息")
    @GetMapping("/me")
    public R<UserVO> me() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        Long userId = (Long) auth.getPrincipal();
        User user = userService.getById(userId);
        return R.ok(UserVO.from(user));
    }

    @Operation(summary = "更新个人信息")
    @PutMapping("/me")
    public R<Void> updateMe(@Size(max = 50, message = "昵称长度不能超过50")
                            @RequestParam(required = false) String nickname,
                            @Size(max = 500, message = "头像地址长度不能超过500")
                            @RequestParam(required = false) String avatarUrl) {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        Long userId = (Long) auth.getPrincipal();
        userService.updateInfo(userId, nickname, avatarUrl);
        return R.ok();
    }

    private String extractBearerToken(String bearer) {
        if (bearer == null || !bearer.startsWith(BEARER_PREFIX)) {
            throw new IllegalArgumentException("Authorization header must start with Bearer");
        }
        return bearer.substring(BEARER_PREFIX.length());
    }
}
