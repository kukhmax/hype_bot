FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# не root; данные и логи — в томе /app/data и /app/logs
RUN useradd -r -u 10002 bot && mkdir -p data logs && chown -R bot /app/data /app/logs
USER bot
CMD ["python", "main.py"]
