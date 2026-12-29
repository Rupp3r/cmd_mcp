FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.source="https://github.com/Rupp3r/cmd_mcp"
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py host_helper.py ./
EXPOSE 3000
CMD ["python", "/app/server.py"]
