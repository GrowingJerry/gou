# 测试镜像：在运行时镜像上补装开发期依赖（fakeredis 等），供 scripts/run_backend_tests.py --docker 使用。
# 构建（缓存命中时数秒）：
#   docker build -f docker/test.Dockerfile --build-arg BASE_IMAGE=uitestplatform-web -t uitestplatform-web-test .
# 只改业务代码时无需重建：跑测器把 backend/ 以 bind mount 挂进容器，直接跑工作树代码。
ARG BASE_IMAGE=uitestplatform-web
FROM ${BASE_IMAGE}

COPY backend/requirements.txt backend/requirements-dev.txt /tmp/deps/
RUN pip install --no-cache-dir -r /tmp/deps/requirements-dev.txt
