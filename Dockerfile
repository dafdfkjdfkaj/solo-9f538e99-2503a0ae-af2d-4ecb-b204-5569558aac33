FROM debian:bookworm-slim

# Icarus Verilog + Yosys（Debian bookworm 官方源），Python 运行 FastAPI
RUN apt-get update && apt-get install -y --no-install-recommends \
        iverilog \
        yosys \
        python3 \
        python3-pip \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先装 Python 依赖，利用层缓存
COPY requirements.txt /app/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

COPY . /app

EXPOSE 8000
# 容器内工具直接在 PATH 上；临时仿真目录落在 /tmp
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
