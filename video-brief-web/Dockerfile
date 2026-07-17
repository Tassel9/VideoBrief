FROM node:24.11.0-alpine3.22 AS builder
WORKDIR /workspace/video-brief-web
COPY video-brief-web/package*.json ./
RUN npm ci
COPY video-brief-web/ ./
RUN npm run build

FROM nginx:1.27.5-alpine3.21
COPY video-brief-web/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /workspace/video-brief-web/dist /usr/share/nginx/html
EXPOSE 80
