FROM eclipse-temurin:17-jre-alpine

# 安装 FFmpeg（用于音频提取）
RUN apk add --no-cache ffmpeg

WORKDIR /app

# 复制 JAR
COPY target/video-brief-worker-*.jar app.jar

# 创建临时目录
RUN mkdir -p /tmp/videobrief/audio

ENTRYPOINT ["java", "-Xmx512m", "-Xms256m", "-jar", "app.jar"]
