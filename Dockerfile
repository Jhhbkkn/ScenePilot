FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 TASK_DESK_DATA=/app/var
WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock && pip check
COPY . .
RUN useradd --uid 10001 --create-home appuser && mkdir -p /app/var && chown -R appuser:appuser /app
USER appuser
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=3)"
CMD ["python", "-m", "assistant_app", "serve", "--host", "0.0.0.0", "--port", "8765"]
