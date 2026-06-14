package com.videobrief.model.vo;

import com.videobrief.model.entity.User;
import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.time.LocalDateTime;

@Data
@NoArgsConstructor
@AllArgsConstructor
public class UserVO {

    private Long id;
    private String phone;
    private String nickname;
    private String avatarUrl;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;

    public static UserVO from(User user) {
        if (user == null) {
            return null;
        }
        return new UserVO(
                user.getId(),
                maskPhone(user.getPhone()),
                user.getNickname(),
                user.getAvatarUrl(),
                user.getGmtCreate(),
                user.getGmtModified());
    }

    private static String maskPhone(String phone) {
        if (phone == null || phone.length() < 7) {
            return phone;
        }
        return phone.substring(0, 3) + "****" + phone.substring(phone.length() - 4);
    }
}
