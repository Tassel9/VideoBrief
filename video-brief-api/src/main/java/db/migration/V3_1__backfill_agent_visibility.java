package db.migration;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.policy.AgentRequestKeyPolicy;
import org.flywaydb.core.api.migration.BaseJavaMigration;
import org.flywaydb.core.api.migration.Context;

import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.util.List;

public class V3_1__backfill_agent_visibility extends BaseJavaMigration {
    private final ObjectMapper objectMapper = new ObjectMapper();

    @Override
    public void migrate(Context context) throws Exception {
        String select = "SELECT id, file_id, request_user_id, goal, artifact_types, request_key, "
                + "pipeline_version, model_profile FROM agent_run ORDER BY id";
        try (PreparedStatement query = context.getConnection().prepareStatement(select);
             ResultSet rows = query.executeQuery();
             PreparedStatement update = context.getConnection().prepareStatement(
                     "UPDATE agent_run SET visibility = ?, request_key = ? WHERE id = ?")) {
            while (rows.next()) {
                long id = rows.getLong("id");
                long fileId = rows.getLong("file_id");
                long requestUserId = rows.getLong("request_user_id");
                String goal = rows.getString("goal");
                String oldKey = rows.getString("request_key");
                List<String> artifacts = parseArtifacts(rows.getString("artifact_types"));
                boolean exactDefault = AgentRequestKeyPolicy.DEFAULT_GOAL.equals(goal)
                        && AgentRequestKeyPolicy.DEFAULT_ARTIFACTS.equals(artifacts);
                String expected = exactDefault
                        ? AgentRequestKeyPolicy.legacyGlobalRequestKey(fileId, goal, artifacts,
                        rows.getString("pipeline_version"), rows.getString("model_profile"))
                        : null;
                boolean global = exactDefault && oldKey.equals(expected);
                update.setString(1, global ? "GLOBAL_DEFAULT" : "PRIVATE");
                update.setString(2, global ? oldKey
                        : AgentRequestKeyPolicy.legacyPrivateRequestKey(requestUserId, oldKey));
                update.setLong(3, id);
                update.addBatch();
            }
            update.executeBatch();
        }
    }

    private List<String> parseArtifacts(String json) {
        try {
            List<String> values = objectMapper.readValue(json, new TypeReference<>() { });
            List<String> normalized = AgentRequestKeyPolicy.normalizeArtifacts(values);
            return values != null && values.size() == normalized.size() ? normalized : List.of();
        } catch (Exception ignored) {
            return List.of();
        }
    }
}
