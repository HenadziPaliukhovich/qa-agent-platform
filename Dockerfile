FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY backend/services/requirements.txt /app/backend/services/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/services/requirements.txt

COPY backend /app/backend
COPY frontend /app/frontend
COPY scripts /app/scripts

# Any user can read the code, nobody in the container can change it.
RUN useradd --system --uid 10001 --no-create-home app
USER 10001

EXPOSE 8001 8002 8003 8004 8005
