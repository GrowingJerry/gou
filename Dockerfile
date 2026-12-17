# syntax=docker/dockerfile:1
# UITestPlatform 一体化镜像：前端构建 + 后端运行时 + Playwright Chromium + Xvfb 虚拟桌面
# 服务形态由 docker-compose 的 command 决定（web/asgi/scheduler/qcluster 共用本镜像）

# ---- 前端构建 ----
FROM node:24-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- 运行时 ----
FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings.prod

# Xvfb：录制/执行需要 headed Chromium，容器无物理桌面，统一走虚拟桌面 :99（风险表 R-1 的容器化解法）
RUN apt-get update \
    && apt-get install -y --no-install-recommends xvfb antiword \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt \
    && playwright install chromium --with-deps

COPY backend/ backend/
COPY scripts/ scripts/
COPY docker/entrypoint.sh /entrypoint.sh
COPY --from=frontend /build/frontend/dist frontend/dist
COPY agent_packages/ agent_packages/
RUN chmod +x /entrypoint.sh

WORKDIR /app/backend
EXPOSE 8000
ENTRYPOINT ["/entrypoint.sh"]
