package com.videobrief.service.impl;

import cn.hutool.core.util.RandomUtil;
import cn.hutool.core.util.StrUtil;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import com.videobrief.common.exception.BizException;
import com.videobrief.common.utils.JwtUtils;
import com.videobrief.model.dto.LoginDTO;
import com.videobrief.model.dto.RegisterDTO;
import com.videobrief.model.entity.User;
import com.videobrief.service.UserMapper;
import com.videobrief.service.UserService;
import lombok.RequiredArgsConstructor;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.TimeUnit;

/**
 * 用户服务实现
 */
@Service
@RequiredArgsConstructor
public class UserServiceImpl extends ServiceImpl<UserMapper, User> implements UserService {

    private final StringRedisTemplate stringRedisTemplate;
    private static final String CODE_PREFIX = "verify:code:";
    private static final BCryptPasswordEncoder ENCODER = new BCryptPasswordEncoder();

    @Override
    public void sendCode(String phone) {
        String code = RandomUtil.randomNumbers(6);
        stringRedisTemplate.opsForValue().set(CODE_PREFIX + phone, code, 5, TimeUnit.MINUTES);
        // TODO: 对接真实短信服务，当前开发环境打印到控制台
        System.out.println("======= 验证码(" + phone + "): " + code + " =======");
    }

    @Override
    @Transactional
    public User register(RegisterDTO dto) {
        // 校验验证码
        String cachedCode = stringRedisTemplate.opsForValue().get(CODE_PREFIX + dto.getPhone());
        if (StrUtil.isBlank(cachedCode) || !cachedCode.equals(dto.getCode())) {
            throw new BizException("验证码错误或已过期");
        }

        // 校验手机号是否已注册
        User exist = getOne(Wrappers.<User>lambdaQuery().eq(User::getPhone, dto.getPhone()));
        if (exist != null) {
            throw new BizException("该手机号已注册");
        }

        // 创建用户
        User user = new User();
        user.setPhone(dto.getPhone());
        user.setPassword(ENCODER.encode(dto.getPassword()));
        user.setNickname("用户" + dto.getPhone().substring(7));
        user.setCreateTime(LocalDateTime.now());
        save(user);

        // 删除已用验证码
        stringRedisTemplate.delete(CODE_PREFIX + dto.getPhone());
        return user;
    }

    @Override
    public Map<String, String> login(LoginDTO dto) {
        User user = getOne(Wrappers.<User>lambdaQuery().eq(User::getPhone, dto.getPhone()));
        if (user == null) {
            throw new BizException("用户不存在");
        }
        if (!ENCODER.matches(dto.getPassword(), user.getPassword())) {
            throw new BizException("密码错误");
        }

        String accessToken = JwtUtils.createAccessToken(user.getId(), user.getPhone());
        String refreshToken = JwtUtils.createRefreshToken(user.getId());

        // 缓存 refreshToken
        stringRedisTemplate.opsForValue().set(
                "refresh:token:" + user.getId(), refreshToken, 7, TimeUnit.DAYS);

        Map<String, String> result = new HashMap<>();
        result.put("accessToken", accessToken);
        result.put("refreshToken", refreshToken);
        return result;
    }

    @Override
    public String refreshToken(String refreshToken) {
        if (JwtUtils.isExpired(refreshToken)) {
            throw new BizException(401, "refreshToken 已过期，请重新登录");
        }

        Long userId = JwtUtils.getUserId(refreshToken);
        String cached = stringRedisTemplate.opsForValue().get("refresh:token:" + userId);
        if (!refreshToken.equals(cached)) {
            throw new BizException(401, "refreshToken 无效");
        }

        User user = getById(userId);
        if (user == null) {
            throw new BizException("用户不存在");
        }

        return JwtUtils.createAccessToken(user.getId(), user.getPhone());
    }

    @Override
    public User getById(Long userId) {
        User user = super.getById(userId);
        if (user == null) {
            throw new BizException("用户不存在");
        }
        return user;
    }

    @Override
    public void updateInfo(Long userId, String nickname, String avatarUrl) {
        User user = new User();
        user.setId(userId);
        user.setNickname(nickname);
        user.setAvatarUrl(avatarUrl);
        updateById(user);
    }
}
