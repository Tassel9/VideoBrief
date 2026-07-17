# syntax=docker/dockerfile:1
FROM maven:3.9.11-eclipse-temurin-17-alpine AS builder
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
COPY video-brief-api/src video-brief-api/src
RUN --mount=type=cache,target=/root/.m2 mvn -pl video-brief-api -am -DskipTests package

FROM eclipse-temurin:17.0.18_8-jre-alpine-3.23
ARG FFMPEG_VERSION=8.0.1-r1
RUN apk add --no-cache "ffmpeg=${FFMPEG_VERSION}"
WORKDIR /app
COPY --from=builder /workspace/video-brief-api/target/video-brief-api-*.jar app.jar
RUN mkdir -p /var/lib/videobrief/upload/multipart /var/lib/videobrief/upload/merge
EXPOSE 8080 8081
ENTRYPOINT ["java", "-Xmx512m", "-Xms256m", "-jar", "app.jar"]
