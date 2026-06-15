FROM eclipse-temurin:17-jre-alpine

WORKDIR /app

# 复制 JAR
COPY target/video-brief-api-*.jar app.jar

# 创建临时目录
RUN mkdir -p /tmp/videobrief/upload /tmp/videobrief/merge

EXPOSE 8080

ENTRYPOINT ["java", "-Xmx512m", "-Xms256m", "-jar", "app.jar"]
