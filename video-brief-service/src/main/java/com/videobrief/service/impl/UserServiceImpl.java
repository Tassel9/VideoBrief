package com.videobrief.service.impl;

import cn.hutool.core.util.StrUtil;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;
import com.videobrief.common.exception.BizException;
import com.videobrief.common.utils.JwtUtils;
import com.videobrief.model.dto.LoginDTO;
import com.videobrief.model.dto.RegisterDTO;
import com.videobrief.model.entity.User;
import com.videobrief.model.vo.TokenVO;
import com.videobrief.model.vo.SendCodeVO;
import com.videobrief.service.UserService;
import com.videobrief.service.sms.SmsSender;
import com.videobrief.service.mapper.UserMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.concurrent.TimeUnit;

/**
 * 用户服务实现
 */
@Service
@Slf4j
@RequiredArgsConstructor
public class UserServiceImpl extends ServiceImpl<UserMapper, User> implements UserService {

    private final StringRedisTemplate stringRedisTemplate;
    private final ObjectProvider<SmsSender> smsSenderProvider;
    private static final String CODE_PREFIX = "verify:code:";
    private static final String CODE_LOCK_PREFIX = "verify:lock:";
    private static final String CODE_LIMIT_PREFIX = "verify:limit:";
    private static final String REFRESH_TOKEN_PREFIX = "refresh:token:";
    private static final int CODE_TTL_MINUTES = 5;
    private static final int CODE_SEND_INTERVAL_SECONDS = 60;
    private static final int MAX_CODE_SEND_PER_HOUR = 5;
    private static final int REFRESH_TOKEN_TTL_DAYS = 7;
    private static final BCryptPasswordEncoder ENCODER = new BCryptPasswordEncoder();

    @Override
    public SendCodeVO sendCode(String phone) {
        String lockKey = CODE_LOCK_PREFIX + phone;
        if (Boolean.TRUE.equals(stringRedisTemplate.hasKey(lockKey))) {
            throw new BizException("验证码发送过于频繁，请稍后再试");
        }

        String limitKey = CODE_LIMIT_PREFIX + phone;
        Long count = stringRedisTemplate.opsForValue().increment(limitKey);
        if (count != null && count == 1L) {
            stringRedisTemplate.expire(limitKey, 1, TimeUnit.HOURS);
        }
        if (count != null && count > MAX_CODE_SEND_PER_HOUR) {
            throw new BizException("验证码发送次数过多，请一小时后再试");
        }

        SmsSender sender = smsSenderProvider.getIfAvailable();
        if (sender == null) {
            throw new BizException(503, "短信服务未配置");
        }
        SmsSender.Delivery delivery = sender.send(phone);
        String code = delivery.code();
        stringRedisTemplate.opsForValue().set(CODE_PREFIX + phone, code, CODE_TTL_MINUTES, TimeUnit.MINUTES);
        stringRedisTemplate.opsForValue().set(lockKey, "1", CODE_SEND_INTERVAL_SECONDS, TimeUnit.SECONDS);
        log.info("verification code delivery accepted, phone={}", maskPhone(phone));
        return delivery.exposeCode() ? new SendCodeVO(code) : SendCodeVO.hidden();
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
        user.setGmtCreate(LocalDateTime.now());
        user.setGmtModified(LocalDateTime.now());
        save(user);

        // 删除已用验证码
        stringRedisTemplate.delete(CODE_PREFIX + dto.getPhone());
        return user;
    }

    @Override
    public TokenVO login(LoginDTO dto) {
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
                REFRESH_TOKEN_PREFIX + user.getId(), refreshToken, REFRESH_TOKEN_TTL_DAYS, TimeUnit.DAYS);

        return TokenVO.of(accessToken, refreshToken);
    }

    @Override
    public String refreshToken(String refreshToken) {
        if (JwtUtils.isExpired(refreshToken)) {
            throw new BizException(401, "refreshToken 已过期，请重新登录");
        }

        Long userId = JwtUtils.getUserId(refreshToken);
        String cached = stringRedisTemplate.opsForValue().get(REFRESH_TOKEN_PREFIX + userId);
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
        user.setGmtModified(LocalDateTime.now());
        updateById(user);
    }

    private String maskPhone(String phone) {
        if (phone == null || phone.length() < 7) {
            return phone;
        }
        return phone.substring(0, 3) + "****" + phone.substring(phone.length() - 4);
    }
}
