package db.migration;

import com.videobrief.common.utils.HashUtils;
import org.flywaydb.core.api.migration.BaseJavaMigration;
import org.flywaydb.core.api.migration.Context;

import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.util.ArrayList;
import java.util.List;

public class V3_2__backfill_context_version extends BaseJavaMigration {
    @Override
    public void migrate(Context context) throws Exception {
        List<Long> fileIds = new ArrayList<>();
        try (PreparedStatement query = context.getConnection().prepareStatement(
                "SELECT DISTINCT file_id FROM video_context_segment ORDER BY file_id");
             ResultSet rows = query.executeQuery()) {
            while (rows.next()) {
                fileIds.add(rows.getLong(1));
            }
        }
        try (PreparedStatement segments = context.getConnection().prepareStatement(
                "SELECT segment_index, context_hash FROM video_context_segment "
                        + "WHERE file_id = ? ORDER BY segment_index");
             PreparedStatement update = context.getConnection().prepareStatement(
                     "UPDATE video_analysis_task SET context_version = ? WHERE file_id = ?")) {
            for (Long fileId : fileIds) {
                segments.setLong(1, fileId);
                StringBuilder seed = new StringBuilder("legacy-context-v1|");
                try (ResultSet rows = segments.executeQuery()) {
                    while (rows.next()) {
                        seed.append(rows.getInt("segment_index")).append(':')
                                .append(rows.getString("context_hash")).append('|');
                    }
                }
                update.setString(1, HashUtils.sha256(seed.toString()));
                update.setLong(2, fileId);
                update.addBatch();
            }
            update.executeBatch();
        }
    }
}
