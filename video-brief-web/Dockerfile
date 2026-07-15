FROM node:24-alpine AS builder
WORKDIR /workspace/video-brief-web
COPY video-brief-web/package*.json ./
RUN npm ci
COPY video-brief-web/ ./
RUN npm run build

FROM nginx:1.27-alpine
COPY video-brief-web/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /workspace/video-brief-web/dist /usr/share/nginx/html
EXPOSE 80
