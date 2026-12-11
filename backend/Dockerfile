FROM python:3.12-slim

WORKDIR /app
COPY backend/pyproject.toml ./
RUN pip install --no-cache-dir .
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
COPY config /config
COPY prompts /prompts
COPY data/kb /data/kb

ENV CONFIG_DIR=/config
ENV PROMPTS_DIR=/prompts
ENV KB_DATA_DIR=/data/kb
ENV RATES_PATH=/data/kb/rates.json

EXPOSE 8002
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
