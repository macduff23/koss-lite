FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv/koss

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Package the FastAPI server as the `app` package and the UI as `app/static`.
COPY server/ ./app/
COPY ui/ ./app/static/
COPY connector/ ./app/desktop_connector/

RUN mv ./app/app_main.py ./app/main.py \
    && rm -rf ./app/__pycache__ ./app/*.pyc \
    && touch ./app/__init__.py \
    && useradd --uid 10001 --create-home koss \
    && mkdir -p /data \
    && chown -R koss:koss /data /srv/koss

USER koss
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
