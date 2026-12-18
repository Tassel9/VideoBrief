package com.example.server.service.rag.impl;

import com.alibaba.fastjson2.JSON;
import com.alibaba.fastjson2.JSONArray;
import com.alibaba.fastjson2.JSONObject;
import com.example.server.service.rag.EmbeddingClient;
import com.example.server.service.rag.EmbeddingResult;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.concurrent.TimeUnit;

@Component
public class HttpEmbeddingClient implements EmbeddingClient {

    @Value("${ai.embedding.api-key:}")
    private String apiKey;

    @Value("${ai.embedding.base-url:}")
    private String baseUrl;

    @Value("${ai.embedding.model:}")
    private String model;

    @Value("${ai.embedding.dimension:1024}")
    private int dimension;

    private final OkHttpClient client = new OkHttpClient.Builder()
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(120, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .build();

    @Override
    public EmbeddingResult embed(String text) {
        return embedBatch(List.of(text)).get(0);
    }

    @Override
    public List<EmbeddingResult> embedBatch(List<String> texts) {
        if (apiKey == null || apiKey.isBlank()) {
            throw new IllegalStateException("Embedding API Key 未配置");
        }
        if (baseUrl == null || baseUrl.isBlank()) {
            throw new IllegalStateException("Embedding base-url 未配置");
        }
        if (model == null || model.isBlank()) {
            throw new IllegalStateException("Embedding model 未配置");
        }
        if (texts == null || texts.isEmpty()) {
            return List.of();
        }

        JSONObject jsonBody = new JSONObject();
        jsonBody.put("model", model);
        jsonBody.put("input", texts);

        Request request = new Request.Builder()
                .url(normalizeBaseUrl(baseUrl) + "/embeddings")
                .addHeader("Authorization", "Bearer " + apiKey)
                .addHeader("Content-Type", "application/json")
                .post(RequestBody.create(jsonBody.toString(), MediaType.parse("application/json; charset=utf-8")))
                .build();

        try (Response response = client.newCall(request).execute()) {
            String body = response.body() == null ? "" : response.body().string();
            if (!response.isSuccessful()) {
                throw new IllegalStateException("Embedding 请求失败: " + response.code() + " - " + body);
            }

            JSONArray data = JSON.parseObject(body).getJSONArray("data");
            if (data == null || data.isEmpty()) {
                throw new IllegalStateException("Embedding 响应缺少 data");
            }

            List<IndexedEmbedding> indexed = new ArrayList<>();
            for (int i = 0; i < data.size(); i++) {
                JSONObject item = data.getJSONObject(i);
                int index = item.containsKey("index") ? item.getIntValue("index") : i;
                indexed.add(new IndexedEmbedding(index, toVector(item.getJSONArray("embedding"))));
            }

            indexed.sort(Comparator.comparingInt(IndexedEmbedding::index));
            List<EmbeddingResult> results = new ArrayList<>();
            for (IndexedEmbedding item : indexed) {
                float[] vector = item.vector();
                if (vector.length != dimension) {
                    throw new IllegalStateException("Embedding 维度不匹配，期望 " + dimension + "，实际 " + vector.length);
                }
                results.add(new EmbeddingResult(vector, model, dimension));
            }
            return results;
        } catch (IOException e) {
            throw new IllegalStateException("Embedding 网络请求失败: " + e.getMessage(), e);
        }
    }

    @Override
    public String model() {
        return model;
    }

    @Override
    public int dimension() {
        return dimension;
    }

    private float[] toVector(JSONArray values) {
        if (values == null || values.isEmpty()) {
            throw new IllegalStateException("Embedding 向量为空");
        }
        float[] vector = new float[values.size()];
        for (int i = 0; i < values.size(); i++) {
            vector[i] = values.getFloatValue(i);
        }
        return vector;
    }

    private String normalizeBaseUrl(String value) {
        return value.endsWith("/") ? value.substring(0, value.length() - 1) : value;
    }

    private record IndexedEmbedding(int index, float[] vector) {
    }
}
