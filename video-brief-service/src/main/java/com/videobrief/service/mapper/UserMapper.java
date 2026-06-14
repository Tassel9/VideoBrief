package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.User;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

/**
 * 用户 Mapper
 */
@Mapper
public interface UserMapper extends BaseMapper<User> {

    @Select("""
            SELECT id, phone, password, nickname, avatar_url, gmt_create, gmt_modified
            FROM tb_user
            WHERE phone = #{phone}
            """)
    User selectByPhone(String phone);
}
