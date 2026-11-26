FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY src ./src
COPY data/pediatric_dict.txt ./data/pediatric_dict.txt

RUN pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple && \
    pip install . -i https://pypi.tuna.tsinghua.edu.cn/simple && \
    mkdir -p /usr/local/lib/python3.11/site-packages/kb_server/static && \
    cp -r src/kb_server/static/* /usr/local/lib/python3.11/site-packages/kb_server/static/ && \
    mkdir -p /usr/local/lib/python3.11/site-packages/kb_agent/static && \
    cp -r src/kb_agent/static/* /usr/local/lib/python3.11/site-packages/kb_agent/static/

EXPOSE 8000

CMD ["uvicorn", "kb_server.main:app", "--host", "0.0.0.0", "--port", "8000"]
