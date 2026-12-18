package com.example.server.dto;

import com.example.server.entity.User;
import lombok.Data;

@Data
public class UserView {
    private Long id;
    private String username;
    private String nickname;
    private String avatar;
    private String role;

    public static UserView from(User user) {
        if (user == null) {
            return null;
        }
        UserView view = new UserView();
        view.setId(user.getId());
        view.setUsername(user.getUsername());
        view.setNickname(user.getNickname());
        view.setAvatar(user.getAvatar());
        view.setRole(user.getRole());
        return view;
    }
}
