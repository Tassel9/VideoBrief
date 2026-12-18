package com.example.server.service.rag.impl;

import com.alibaba.fastjson2.JSON;
import com.alibaba.fastjson2.JSONArray;
import com.alibaba.fastjson2.JSONObject;
import com.example.server.entity.MediaChunk;
import com.example.server.entity.MediaFile;
import com.example.server.service.rag.EmbeddingResult;
import com.example.server.service.rag.VectorSearchHit;
import com.example.server.service.rag.VectorStoreService;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

@Service
public class QdrantVectorStoreService implements VectorStoreService {

    @Value("${qdrant.host:localhost}")
    private String host;

    @Value("${qdrant.rest-port:6333}")
    private int restPort;

    @Value("${qdrant.api-key:}")
    private String apiKey;

    @Value("${qdrant.collection:video_chunks}")
    private String collection;

    private final OkHttpClient client = new OkHttpClient.Builder()
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .build();

    @Override
    public void ensureCollection(int dimension) {
        Request getRequest = requestBuilder("/collections/" + collection).get().build();
        try (Response response = client.newCall(getRequest).execute()) {
            String responseText = responseBody(response);
            if (response.isSuccessful()) {
                validateCollectionConfig(responseText, dimension);
                return;
            }
            if (response.code() != 404) {
                throw new IllegalStateException("Qdrant collection 检查失败: " + response.code() + " - " + responseText);
            }
        } catch (IOException e) {
            throw new IllegalStateException("Qdrant collection 检查失败: " + e.getMessage(), e);
        }

        JSONObject vectors = new JSONObject();
        vectors.put("size", dimension);
        vectors.put("distance", "Cosine");

        JSONObject body = new JSONObject();
        body.put("vectors", vectors);

        Request createRequest = requestBuilder("/collections/" + collection)
                .put(jsonBody(body))
                .build();
        execute(createRequest, "Qdrant collection 创建失败");
    }

    static void validateCollectionConfig(String responseText, int expectedDimension) {
        JSONObject root = JSON.parseObject(responseText);
        JSONObject vectors = root.getJSONObject("result")
                .getJSONObject("config")
                .getJSONObject("params")
                .getJSONObject("vectors");

        VectorConfig vectorConfig = parseVectorConfig(vectors);
        if (vectorConfig.size() != expectedDimension) {
            throw new IllegalStateException("Qdrant collection vector size mismatch. Expected "
                    + expectedDimension + " but found " + vectorConfig.size()
                    + ". Please rebuild collection or update ai.embedding.dimension.");
        }
        if (!"cosine".equalsIgnoreCase(vectorConfig.distance())) {
            throw new IllegalStateException("Qdrant collection distance mismatch. Expected Cosine but found "
                    + vectorConfig.distance() + ". Please rebuild collection or update qdrant collection config.");
        }
    }

    private static VectorConfig parseVectorConfig(JSONObject vectors) {
        if (vectors == null) {
            throw new IllegalStateException("Qdrant collection vectors config missing.");
        }
        if (vectors.containsKey("size")) {
            Integer size = vectors.getInteger("size");
            String distance = vectors.getString("distance");
            if (size == null || distance == null || distance.isBlank()) {
                throw new IllegalStateException("Qdrant collection vectors config incomplete.");
            }
            return new VectorConfig(size, distance);
        }
        if (vectors.size() == 1) {
            String vectorName = vectors.keySet().iterator().next();
            JSONObject namedVector = vectors.getJSONObject(vectorName);
            Integer size = namedVector == null ? null : namedVector.getInteger("size");
            String distance = namedVector == null ? null : namedVector.getString("distance");
            if (size != null && distance != null && !distance.isBlank()) {
                return new VectorConfig(size, distance);
            }
        }
        throw new IllegalStateException("Unsupported Qdrant collection vectors config.");
    }

    private record VectorConfig(int size, String distance) {
    }

    @Override
    public void upsert(MediaFile mediaFile, List<MediaChunk> chunks, List<EmbeddingResult> embeddings) {
        if (chunks.size() != embeddings.size()) {
            throw new IllegalArgumentException("chunk 数量与 embedding 数量不一致");
        }

        JSONArray points = new JSONArray();
        for (int i = 0; i < chunks.size(); i++) {
            MediaChunk chunk = chunks.get(i);
            EmbeddingResult embedding = embeddings.get(i);

            JSONObject payload = new JSONObject();
            payload.put("mediaId", chunk.getMediaId());
            payload.put("userId", chunk.getUserId());
            payload.put("chunkIndex", chunk.getChunkIndex());
            payload.put("text", chunk.getContent());
            payload.put("filename", mediaFile.getFilename());
            payload.put("embeddingModel", chunk.getEmbeddingModel());
            payload.put("contentHash", chunk.getContentHash());

            JSONObject point = new JSONObject();
            point.put("id", chunk.getVectorId());
            point.put("vector", toJsonArray(embedding.vector()));
            point.put("payload", payload);
            points.add(point);
        }

        JSONObject body = new JSONObject();
        body.put("points", points);

        Request request = requestBuilder("/collections/" + collection + "/points?wait=true")
                .put(jsonBody(body))
                .build();
        execute(request, "Qdrant 向量写入失败");
    }

    @Override
    public List<VectorSearchHit> search(float[] queryVector, Long mediaId, Long userId, int topK) {
        JSONObject body = new JSONObject();
        body.put("vector", toJsonArray(queryVector));
        body.put("limit", topK);
        body.put("with_payload", true);
        body.put("filter", filter(mediaId, userId));

        Request request = requestBuilder("/collections/" + collection + "/points/search")
                .post(jsonBody(body))
                .build();

        try (Response response = client.newCall(request).execute()) {
            String responseText = responseBody(response);
            if (!response.isSuccessful()) {
                throw new IllegalStateException("Qdrant 检索失败: " + response.code() + " - " + responseText);
            }

            JSONArray result = JSON.parseObject(responseText).getJSONArray("result");
            if (result == null || result.isEmpty()) {
                return List.of();
            }

            List<VectorSearchHit> hits = new ArrayList<>();
            for (int i = 0; i < result.size(); i++) {
                JSONObject item = result.getJSONObject(i);
                JSONObject payload = item.getJSONObject("payload");
                if (payload == null) continue;
                hits.add(new VectorSearchHit(
                        String.valueOf(item.get("id")),
                        payload.getIntValue("chunkIndex"),
                        item.getDoubleValue("score"),
                        payload.getString("text")
                ));
            }
            return hits;
        } catch (IOException e) {
            throw new IllegalStateException("Qdrant 检索失败: " + e.getMessage(), e);
        }
    }

    @Override
    public void deleteByMediaId(Long mediaId) {
        JSONObject body = new JSONObject();
        body.put("filter", filter(mediaId, null));

        Request request = requestBuilder("/collections/" + collection + "/points/delete?wait=true")
                .post(jsonBody(body))
                .build();

        try (Response response = client.newCall(request).execute()) {
            if (response.code() == 404) {
                return;
            }
            if (!response.isSuccessful()) {
                throw new IllegalStateException("Qdrant 向量删除失败: " + response.code() + " - " + responseBody(response));
            }
        } catch (IOException e) {
            throw new IllegalStateException("Qdrant 向量删除失败: " + e.getMessage(), e);
        }
    }

    private JSONObject filter(Long mediaId, Long userId) {
        JSONArray must = new JSONArray();
        must.add(match("mediaId", mediaId));
        if (userId != null) {
            must.add(match("userId", userId));
        }
        JSONObject filter = new JSONObject();
        filter.put("must", must);
        return filter;
    }

    private JSONObject match(String key, Object value) {
        JSONObject match = new JSONObject();
        match.put("value", value);

        JSONObject condition = new JSONObject();
        condition.put("key", key);
        condition.put("match", match);
        return condition;
    }

    private JSONArray toJsonArray(float[] vector) {
        JSONArray array = new JSONArray();
        for (float v : vector) {
            array.add(v);
        }
        return array;
    }

    private Request.Builder requestBuilder(String path) {
        Request.Builder builder = new Request.Builder().url(baseUrl() + path);
        if (apiKey != null && !apiKey.isBlank()) {
            builder.addHeader("api-key", apiKey);
        }
        return builder;
    }

    private RequestBody jsonBody(JSONObject body) {
        return RequestBody.create(body.toString(), MediaType.parse("application/json; charset=utf-8"));
    }

    private void execute(Request request, String errorPrefix) {
        try (Response response = client.newCall(request).execute()) {
            if (!response.isSuccessful()) {
                throw new IllegalStateException(errorPrefix + ": " + response.code() + " - " + responseBody(response));
            }
        } catch (IOException e) {
            throw new IllegalStateException(errorPrefix + ": " + e.getMessage(), e);
        }
    }

    private String responseBody(Response response) throws IOException {
        return response.body() == null ? "" : response.body().string();
    }

    private String baseUrl() {
        return "http://" + host + ":" + restPort;
    }
}
