package com.videobrief.worker.provider;

import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.worker.agent.AgentModels;

import java.util.List;

public interface AgentModelProvider {
    AgentModels.AnalysisPlan plan(String goal, List<String> artifactTypes,
                                  List<VideoContextSegment> context);
    AgentModels.StepOutput execute(AgentModels.PlannedStep step, String goal,
                                   List<VideoContextSegment> context,
                                   List<AgentModels.StepOutput> dependencyOutputs);
    AgentModels.Critique critique(String goal, List<AgentModels.StepOutput> outputs,
                                  List<VideoContextSegment> context);
    AgentModels.AnalysisPlan replan(String goal, AgentModels.AnalysisPlan current,
                                    AgentModels.Critique critique,
                                    List<AgentModels.StepOutput> acceptedOutputs);
    String providerName();
    String modelName();
}
