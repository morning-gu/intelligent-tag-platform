# 影视智能标签平台——多阶段容器镜像
#
# 阶段 frontend：node 构建 dist（构建在镜像内完成，部署机无需安装 node）
# 阶段 runtime ：python 依赖 + 代码 + dist；src 经 PYTHONPATH 直挂，不做包安装
#
# 若部署机无法直连 docker.io，可先从可用镜像源拉基础镜像并 retag：
#   docker pull <mirror>/library/node:24-slim     && docker tag <mirror>/library/node:24-slim node:24-slim
#   docker pull <mirror>/library/python:3.12-slim && docker tag <mirror>/library/python:3.12-slim python:3.12-slim

FROM node:24-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --registry=https://registry.npmmirror.com
COPY frontend/ ./
RUN npm run build          # tsc -b && vite build → /build/dist

FROM python:3.12-slim AS runtime
WORKDIR /app
# torch 层独立成层、不 COPY pyproject：缓存键=RUN 命令本身，pyproject 日常改动
# （哪怕只动 dev 依赖/package-data，运行时 deps 未变）不再击穿 170MB 大轮子层。
# 2026-12-04 部署"超时"根因即此：依赖层以 COPY pyproject.toml 为键整层失效，
# download.pytorch.org 实测 ~0.19MB/s，torch-2.15.0+cpu aarch64 轮子 170.7MB
# 需 ~15 分钟且 RUN 内 pip 无进度条，观感即卡死。
# 仍走官方 CPU 索引：aarch64 的 PyPI 默认轮子 461MB（tuna 虽可达但体积 2.7 倍），
# 保镜像精瘦；CPU torch 预装后 sentence-transformers 等依赖解析到已满足的版本，
# 不拉 nvidia-*；需 GPU 推理时改用默认索引。pyproject 的 torch 约束变化时同步 bump 此 pin。
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.15.0
# 其余依赖层以 pyproject.toml 为缓存键：日常依赖改动只重装小包。
# 清单由 tomllib 现解析，避免 pyproject 与 Dockerfile 双份清单漂移
# （仅 project.dependencies，dev 依赖不进运行时镜像）。
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/deps.txt \
 && pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple -r /tmp/deps.txt

# 运行时环境：HF 缓存由 docker run 挂到 /hf-cache；.env 挂到 /app/.env
# （pydantic-settings env_file=".env" 相对进程 CWD=/app 解析）。
ENV PYTHONPATH=/app/src \
    HF_HOME=/hf-cache \
    HF_HUB_OFFLINE=1 \
    PYTHONUNBUFFERED=1

COPY src/ ./src/
# Docker COPY 的目录源语义是「目录**内容**进 dest」（与尾斜杠无关）：
# `COPY alembic/ ... ./` 会把 env.py/script.py.mako/versions 拍平进 /app
# 顶层，镜像里不存在 /app/alembic——而 alembic.ini 的
# script_location=alembic 指向 /app/alembic，容器内 alembic upgrade 因此
# FAILED（2026-11-24 147.3 全新库部署首踩：空库无表 + 迁移目录不可用
# 双层叠加致 crashloop）。dest 必须显式写出目录名（src 行同理所以一直正常）。
COPY alembic.ini run_server.py ./
COPY alembic ./alembic
COPY --from=frontend /build/dist ./frontend/dist

# 权限归一化：COPY 会保留构建上下文的文件模式（受宿主 umask 影响）并把属主
# 变为 root——容器进程以非 root uid 运行时可能无权读取。统一放开读 + 目录
# 执行位，镜像权限自包含、不依赖宿主 umask。
RUN chmod -R a+rX /app

EXPOSE 8100
# 单进程 uvicorn 同时托管 API 与 SPA
# （run_server.py 的 SPA 兜底路由按 /app/frontend/dist 解析，见该文件头部注释）。
CMD ["python", "-m", "uvicorn", "run_server:app", "--host", "0.0.0.0", "--port", "8100"]
