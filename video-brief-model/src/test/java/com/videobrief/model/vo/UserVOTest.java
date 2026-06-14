package com.videobrief.model.vo;

import com.videobrief.model.entity.User;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class UserVOTest {

    @Test
    void fromMasksPhone() {
        User user = new User();
        user.setId(1L);
        user.setPhone("13800138000");
        user.setNickname("tester");

        UserVO vo = UserVO.from(user);

        assertEquals(1L, vo.getId());
        assertEquals("138****8000", vo.getPhone());
        assertEquals("tester", vo.getNickname());
    }
}
