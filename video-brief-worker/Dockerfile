# syntax=docker/dockerfile:1
FROM maven:3.9.11-eclipse-temurin-17 AS builder
WORKDIR /workspace
COPY pom.xml ./
COPY video-brief-common/pom.xml video-brief-common/pom.xml
COPY video-brief-model/pom.xml video-brief-model/pom.xml
COPY video-brief-service/pom.xml video-brief-service/pom.xml
COPY video-brief-api/pom.xml video-brief-api/pom.xml
COPY video-brief-worker/pom.xml video-brief-worker/pom.xml
COPY video-brief-common/src video-brief-common/src
COPY video-brief-model/src video-brief-model/src
COPY video-brief-service/src video-brief-service/src
COPY video-brief-worker/src video-brief-worker/src
RUN --mount=type=cache,target=/root/.m2 mvn -pl video-brief-worker -am -DskipTests package

FROM eclipse-temurin:17-jre-alpine
RUN apk add --no-cache ffmpeg
WORKDIR /app
COPY --from=builder /workspace/video-brief-worker/target/video-brief-worker-*.jar app.jar
RUN mkdir -p /tmp/videobrief/analysis
ENTRYPOINT ["java", "-Xmx768m", "-Xms256m", "-jar", "app.jar"]
