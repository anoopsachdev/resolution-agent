# Build context: repository root (the resolution_agent package is reused, not copied into ai-service/).
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

COPY pyproject.toml ./
COPY resolution_agent ./resolution_agent
RUN pip install --no-cache-dir ".[claude]"

COPY ai-service/requirements.txt ./ai-service/requirements.txt
RUN pip install --no-cache-dir -r ai-service/requirements.txt
COPY ai-service/app ./ai-service/app

WORKDIR /srv/ai-service
RUN useradd --uid 10001 --no-create-home app && chown -R app /srv
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
