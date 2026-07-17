package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import com.baomidou.mybatisplus.annotation.Version;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("agent_run")
public class AgentRun {
    @TableId(type = IdType.AUTO)
    private Long id;
    private Long fileId;
    private Long userVideoId;
    private Long requestUserId;
    private String goal;
    private String goalHash;
    private String artifactTypes;
    private String requestKey;
    private String visibility;
    private String status;
    private String currentPhase;
    private Integer progress;
    private Integer replanCount;
    private Integer maxReplans;
    private Integer modelCallCount;
    private Integer reusedCallCount;
    private String qualityStatus;
    private String errorMsg;
    private String pipelineVersion;
    private String modelProfile;
    private String contextVersion;
    private String leaseOwner;
    private LocalDateTime leaseExpiresAt;
    @Version
    private Integer version;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
