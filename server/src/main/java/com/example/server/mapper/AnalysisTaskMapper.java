package com.example.server.mapper;

import com.example.server.entity.AnalysisTask;
import org.apache.ibatis.annotations.*;

import java.time.LocalDateTime;
import java.util.List;

@Mapper
public interface AnalysisTaskMapper {
    @Insert("""
            INSERT INTO analysis_tasks(task_id,media_id,action,content_hash,user_goal,goal_digest,mode,active_key,revision_json)
            VALUES(#{taskId},#{mediaId},#{action},#{contentHash},#{userGoal},#{goalDigest},#{mode},#{activeKey},#{revisionJson})
            """)
    @Options(useGeneratedKeys = true, keyProperty = "id")
    int insert(AnalysisTask task);

    @Select("SELECT * FROM analysis_tasks WHERE task_id=#{taskId}")
    AnalysisTask find(String taskId);

    @Select("SELECT * FROM analysis_tasks WHERE media_id=#{mediaId} AND goal_digest=#{digest} ORDER BY id DESC LIMIT 1")
    AnalysisTask latest(@Param("mediaId") Long mediaId, @Param("digest") String digest);

    @Select("SELECT COUNT(*) FROM analysis_tasks WHERE active_key IS NOT NULL")
    long countOutstanding();

    @Select("""
            SELECT * FROM analysis_tasks WHERE status='PENDING' AND next_dispatch_at<=#{now}
            AND (quota_token_estimate IS NULL OR dispatch_count>0) ORDER BY id LIMIT 50
            """)
    List<AnalysisTask> due(LocalDateTime now);

    @Select("SELECT DISTINCT reuse_wait_token FROM analysis_tasks WHERE status='WAITING_REUSE'")
    List<String> reuseWaitTokens();

    @Update("""
            UPDATE analysis_tasks SET status='PENDING',reuse_wait_token=NULL,next_dispatch_at=#{now},
            updated_at=CURRENT_TIMESTAMP(3)
            WHERE status='WAITING_REUSE' AND reuse_wait_token=#{token}
            """)
    int releaseReuseWaiters(@Param("token") String token, @Param("now") LocalDateTime now);

    @Update("""
            UPDATE analysis_tasks SET status='WAITING_REUSE',reuse_wait_token=#{token},dispatch_count=0,
            execute_count=#{attempts},last_error=NULL,updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{id} AND execution_version=#{version} AND status='RUNNING'
            """)
    int deferForReuse(@Param("id") String id, @Param("version") long version,
                      @Param("token") String token, @Param("attempts") int attempts);

    @Select("""
            SELECT * FROM analysis_tasks WHERE status='PENDING' AND next_dispatch_at<=#{now}
            AND quota_token_estimate IS NOT NULL AND dispatch_count=0 ORDER BY id LIMIT #{limit}
            """)
    List<AnalysisTask> dueForQuota(@Param("now") LocalDateTime now, @Param("limit") int limit);

    @Select("""
            SELECT COUNT(*) FROM analysis_tasks WHERE status IN ('PENDING','QUEUED')
            AND quota_token_estimate IS NOT NULL AND dispatch_count>0
            """)
    int quotaDispatchesInFlight();

    @Update("""
            UPDATE analysis_tasks SET dispatch_count=dispatch_count+1,next_dispatch_at=#{next},updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{id} AND status='PENDING' AND execution_version=#{version} AND dispatch_count=#{count} AND ((dispatch_count=0 AND started_at IS NULL) OR next_dispatch_at<=#{now}) AND dispatch_count<#{limit}
            """)
    int reserveDispatch(@Param("id") String id, @Param("version") long version, @Param("count") int count, @Param("now") LocalDateTime now,
                        @Param("next") LocalDateTime next, @Param("limit") int limit);

    @Update("UPDATE analysis_tasks SET status='QUEUED',updated_at=CURRENT_TIMESTAMP(3) WHERE task_id=#{id} AND status='PENDING' AND execution_version=#{version} AND dispatch_count=#{count}")
    int queued(@Param("id") String id, @Param("version") long version, @Param("count") int count);

    @Update("UPDATE analysis_tasks SET last_error=#{error},updated_at=CURRENT_TIMESTAMP(3) WHERE task_id=#{id} AND status='PENDING' AND execution_version=#{version} AND dispatch_count=#{count}")
    int dispatchError(@Param("id") String id, @Param("version") long version, @Param("count") int count, @Param("error") String error);

    @Update("""
            UPDATE analysis_tasks SET status='FAILED',active_key=NULL,last_error='消息投递超过次数上限',
            finished_at=CURRENT_TIMESTAMP(3),updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{id} AND status='PENDING' AND execution_version=#{version} AND dispatch_count>=#{limit}
            AND next_dispatch_at<=CURRENT_TIMESTAMP(3)
            """)
    int expirePending(@Param("id") String id, @Param("version") long version, @Param("limit") int limit);

    @Update("""
            UPDATE analysis_tasks SET status='RUNNING',execution_version=execution_version+1,
            quota_token_estimate=NULL,updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{taskId} AND execution_version=#{executionVersion} AND status IN ('PENDING','QUEUED','RETRYING')
            AND NOT (status='PENDING' AND dispatch_count=0 AND (quota_token_estimate IS NOT NULL
                OR (started_at IS NOT NULL AND next_dispatch_at>CURRENT_TIMESTAMP(3))))
            """)
    int claim(AnalysisTask snapshot);

    @Select("""
            SELECT execution_version FROM analysis_tasks
            WHERE task_id=#{id} AND execution_version=#{version} AND status='RUNNING' FOR UPDATE
            """)
    Long lockExecution(@Param("id") String id, @Param("version") long version);

    @Select("SELECT COUNT(*) FROM analysis_tasks WHERE task_id=#{id} AND status='RUNNING' AND execution_version=#{version}")
    int currentExecution(@Param("id") String id, @Param("version") long version);

    @Update("""
            UPDATE analysis_tasks SET execute_count=execute_count+1,started_at=CURRENT_TIMESTAMP(3),updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{id} AND execution_version=#{version} AND status='RUNNING' AND execute_count<#{limit}
            """)
    int startAttempt(@Param("id") String id, @Param("version") long version, @Param("limit") int limit);

    // A quota deferral is scheduling, not a failed execution or broker delivery.
    @Update("""
            UPDATE analysis_tasks SET status='PENDING',execute_count=execute_count-1,dispatch_count=0,
            next_dispatch_at=#{next},quota_token_estimate=#{estimate},last_error=#{reason},updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{id} AND execution_version=#{version} AND status='RUNNING' AND execute_count>0
            """)
    int deferForQuota(@Param("id") String id, @Param("version") long version, @Param("next") LocalDateTime next,
                      @Param("reason") String reason, @Param("estimate") Long estimate);

    @Update("""
            UPDATE analysis_tasks SET status='RETRYING',last_error=#{error},updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{id} AND execution_version=#{version} AND status='RUNNING'
            """)
    int retrying(@Param("id") String id, @Param("version") long version, @Param("error") String error);

    @Update("""
            UPDATE analysis_tasks SET status='PENDING',dispatch_count=0,next_dispatch_at=CURRENT_TIMESTAMP(3),
            last_error=#{error},updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{id} AND execution_version=#{version} AND status='RUNNING'
            """)
    int reschedule(@Param("id") String id, @Param("version") long version, @Param("error") String error);

    @Update("""
            UPDATE analysis_tasks SET status=#{status},result_json=#{result},last_error=#{error},active_key=NULL,
            finished_at=CURRENT_TIMESTAMP(3),updated_at=CURRENT_TIMESTAMP(3)
            WHERE task_id=#{id} AND status='RUNNING'
            """)
    int finish(@Param("id") String id, @Param("status") String status,
               @Param("result") String result, @Param("error") String error);

    @Insert("""
            INSERT INTO failed_analysis_tasks(task_id,media_id,action,mode,content_hash,user_goal,
                attempt_count,error_type,error_message,status,created_at,updated_at)
            SELECT task_id,media_id,action,mode,content_hash,user_goal,execute_count,#{type},#{error},
                'FAILED',CURRENT_TIMESTAMP(3),CURRENT_TIMESTAMP(3)
            FROM analysis_tasks t WHERE task_id=#{id} AND status='RUNNING'
                AND NOT EXISTS (SELECT 1 FROM failed_analysis_tasks f WHERE f.task_id=t.task_id)
            """)
    int insertFailure(@Param("id") String id, @Param("type") String type, @Param("error") String error);

    @Update("""
            UPDATE analysis_tasks SET status='PENDING',execution_version=execution_version+1,dispatch_count=0,next_dispatch_at=CURRENT_TIMESTAMP(3),
            last_error='上次进程中断，等待恢复',updated_at=CURRENT_TIMESTAMP(3)
            WHERE status IN ('RUNNING','RETRYING')
            """)
    int recoverInterrupted();

    @Select("SELECT * FROM analysis_tasks WHERE status='RUNNING' AND started_at<#{cutoff} ORDER BY id LIMIT 50")
    List<AnalysisTask> overdue(LocalDateTime cutoff);
}
