FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 ENV=production
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Migrations first, then the app. Railway supplies PORT.
CMD alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips "*"
