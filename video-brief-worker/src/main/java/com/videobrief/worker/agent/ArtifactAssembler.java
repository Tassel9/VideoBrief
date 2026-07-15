package com.videobrief.worker.agent;

import com.videobrief.model.vo.VideoBriefArtifactV1;
import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

@Component
public class ArtifactAssembler {
    public VideoBriefArtifactV1 assemble(Long runId, Long fileId,
                                         List<AgentModels.StepOutput> outputs,
                                         String qualityStatus, int replanRounds,
                                         List<String> issues) {
        String overview = "";
        List<VideoBriefArtifactV1.Chapter> chapters = new ArrayList<>();
        List<VideoBriefArtifactV1.EvidenceItem> keyPoints = new ArrayList<>();
        List<VideoBriefArtifactV1.TimelineItem> timeline = new ArrayList<>();
        List<VideoBriefArtifactV1.EvidenceItem> actions = new ArrayList<>();
        for (AgentModels.StepOutput output : outputs) {
            switch (normalize(output.stepType())) {
                case "SUMMARY" -> overview = output.narrative();
                case "CHAPTERS" -> output.items().forEach(item -> chapters.add(
                        VideoBriefArtifactV1.Chapter.builder().title(item.title())
                                .startMs(item.startMs()).endMs(item.endMs()).summary(item.text())
                                .evidenceIds(item.evidenceIds()).build()));
                case "KEY_POINTS" -> output.items().forEach(item -> keyPoints.add(
                        VideoBriefArtifactV1.EvidenceItem.builder().text(item.text())
                                .evidenceIds(item.evidenceIds()).build()));
                case "TIMELINE" -> output.items().forEach(item -> timeline.add(
                        VideoBriefArtifactV1.TimelineItem.builder().startMs(item.startMs())
                                .endMs(item.endMs()).event(item.text()).evidenceIds(item.evidenceIds()).build()));
                case "ACTION_ITEMS" -> output.items().forEach(item -> actions.add(
                        VideoBriefArtifactV1.EvidenceItem.builder().text(item.text())
                                .evidenceIds(item.evidenceIds()).build()));
                default -> { }
            }
        }
        return VideoBriefArtifactV1.builder().runId(runId).fileId(fileId).overview(overview)
                .chapters(chapters).keyPoints(keyPoints).timeline(timeline).actionItems(actions)
                .quality(VideoBriefArtifactV1.Quality.builder().status(qualityStatus)
                        .replanRounds(replanRounds).issues(issues).build()).build();
    }

    private String normalize(String value) {
        return value == null ? "" : value.trim().toUpperCase(Locale.ROOT);
    }
}
