package com.videobrief.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.videobrief.model.entity.MessageOutbox;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.util.List;

@Mapper
public interface MessageOutboxMapper extends BaseMapper<MessageOutbox> {
    @Select("SELECT * FROM message_outbox WHERE event_key = #{eventKey} LIMIT 1")
    MessageOutbox selectByEventKey(String eventKey);

    @Select("SELECT * FROM message_outbox WHERE id = #{id} LIMIT 1")
    MessageOutbox selectClaimedById(Long id);

    @Select("""
            SELECT current.* FROM message_outbox current
            WHERE current.next_attempt_at <= NOW()
              AND (current.status = 'PENDING'
                   OR (current.status = 'SENDING' AND current.lease_expires_at < NOW()))
              AND NOT EXISTS (
                  SELECT 1 FROM message_outbox prior
                  WHERE prior.aggregate_type = current.aggregate_type
                    AND prior.aggregate_id = current.aggregate_id
                    AND prior.aggregate_version < current.aggregate_version
                    AND prior.status <> 'PUBLISHED'
              )
            ORDER BY current.gmt_create, current.id
            LIMIT #{limit}
            """)
    List<MessageOutbox> selectPublishable(int limit);

    @Update("""
            UPDATE message_outbox
            SET status = 'SENDING', lease_owner = #{owner},
                lease_expires_at = TIMESTAMPADD(SECOND, #{leaseSeconds}, NOW()),
                version = version + 1, gmt_modified = NOW()
            WHERE id = #{id} AND version = #{version}
              AND next_attempt_at <= NOW()
              AND (status = 'PENDING' OR (status = 'SENDING' AND lease_expires_at < NOW()))
            """)
    int claim(Long id, Integer version, String owner, int leaseSeconds);

    @Update("""
            UPDATE message_outbox
            SET status = 'PUBLISHED', published_at = NOW(), lease_owner = NULL,
                lease_expires_at = NULL, last_error = NULL, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'SENDING' AND lease_owner = #{owner} AND version = #{version}
            """)
    int markPublished(Long id, String owner, Integer version);

    @Update("""
            UPDATE message_outbox
            SET status = 'PENDING', attempt_count = attempt_count + 1,
                next_attempt_at = TIMESTAMPADD(SECOND, #{delaySeconds}, NOW()),
                lease_owner = NULL, lease_expires_at = NULL, last_error = #{error}, gmt_modified = NOW()
            WHERE id = #{id} AND status = 'SENDING' AND lease_owner = #{owner} AND version = #{version}
            """)
    int markFailed(Long id, String owner, Integer version, int delaySeconds, String error);

    @Update("""
            UPDATE message_outbox
            SET status = 'PENDING', next_attempt_at = NOW(), lease_owner = NULL,
                lease_expires_at = NULL, version = version + 1, gmt_modified = NOW()
            WHERE event_key = #{eventKey}
              AND (status = 'PUBLISHED' OR (status = 'SENDING' AND lease_expires_at < NOW()))
            """)
    int resetForReplay(String eventKey);

    @org.apache.ibatis.annotations.Delete("""
            DELETE current FROM message_outbox current
            LEFT JOIN video_analysis_task task
              ON current.aggregate_type = 'PARSE_TASK' AND task.id = current.aggregate_id
            LEFT JOIN agent_run run
              ON current.aggregate_type = 'AGENT_RUN' AND run.id = current.aggregate_id
            WHERE current.status = 'PUBLISHED'
              AND current.published_at < TIMESTAMPADD(DAY, -#{retentionDays}, NOW())
              AND ((current.aggregate_type = 'PARSE_TASK' AND task.status IN ('SUCCESS', 'FAILED'))
                OR (current.aggregate_type = 'AGENT_RUN' AND run.status IN ('SUCCESS', 'FAILED')))
            """)
    int deletePublishedTerminal(int retentionDays);
}
