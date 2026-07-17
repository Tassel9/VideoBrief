package com.videobrief.service;

import com.videobrief.model.dto.LoginDTO;
import com.videobrief.model.dto.RegisterDTO;
import com.videobrief.model.entity.User;
import com.videobrief.model.vo.TokenVO;
import com.videobrief.model.vo.SendCodeVO;

/**
 * 用户服务接口
 */
public interface UserService {

    /**
     * 发送验证码
     */
    SendCodeVO sendCode(String phone);

    /**
     * 用户注册
     */
    User register(RegisterDTO dto);

    /**
     * 用户登录，返回访问令牌和刷新令牌
     */
    TokenVO login(LoginDTO dto);

    /**
     * 刷新 token
     */
    String refreshToken(String refreshToken);

    /**
     * 根据 ID 获取用户
     */
    User getById(Long userId);

    /**
     * 更新用户信息
     */
    void updateInfo(Long userId, String nickname, String avatarUrl);
}
