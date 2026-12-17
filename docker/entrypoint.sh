#!/bin/bash
# 容器入口：显示通道选择（宿主桌面 / Xvfb 虚拟桌面）→ collectstatic → migrate（幂等，仅 RUN_INIT=1）→ 启动本服务命令
set -e
cd /app/backend

# 人工交互类浏览器（登录态捕获/人工录制/重新拾取）优先渲染到宿主桌面：compose 把宿主 X11 套接字目录
# 只读挂到 /tmp/.x11-host，这里按 DISPLAY 把对应套接字链接进 /tmp/.X11-unix（X 客户端固定读该目录）。
# 未设置 HEADED_DISPLAY 或套接字不存在时回退容器内 Xvfb，此时 UITEST_HEADED_VISIBLE=0（人工捕获会被拦下）。
if [ -n "${DISPLAY:-}" ]; then
  display_num="${DISPLAY#*:}"
  display_num="${display_num%%.*}"
  if [ -S "/tmp/.x11-host/X${display_num}" ]; then
    mkdir -p /tmp/.X11-unix
    ln -sfn "/tmp/.x11-host/X${display_num}" "/tmp/.X11-unix/X${display_num}"
    export UITEST_HEADED_VISIBLE=1
    echo "headed 浏览器渲染到宿主桌面: DISPLAY=${DISPLAY}"
  else
    # 未挂载宿主桌面目录（asgi/scheduler 等无浏览器服务）静默回退；挂了目录却无套接字才告警
    if [ -d /tmp/.x11-host ]; then
      echo "警告：DISPLAY=${DISPLAY} 无可用 X 套接字，回退容器内 Xvfb" >&2
    fi
    unset DISPLAY
  fi
fi

# headed Chromium 虚拟桌面（无宿主桌面时的兜底；DISABLE_XVFB=1 可关闭——如纯 API 复跑场景）
# 用套接字判存活而非 pgrep：slim 镜像无 procps，pgrep 缺失会误判为未启动而重复拉起
if [ "${DISABLE_XVFB:-0}" != "1" ] && [ -z "${DISPLAY:-}" ] && [ ! -S /tmp/.X11-unix/X99 ]; then
  Xvfb :99 -screen 0 1280x720x24 >/dev/null 2>&1 &
  export DISPLAY=:99
fi
export UITEST_HEADED_VISIBLE="${UITEST_HEADED_VISIBLE:-0}"

if [ "${RUN_INIT:-1}" = "1" ]; then
  python manage.py collectstatic --noinput >/dev/null
  python manage.py migrate --noinput
fi

exec "$@"
