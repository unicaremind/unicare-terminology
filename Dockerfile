FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src
COPY pyproject.toml README.md /app/
COPY src /app/src
# cli.migrate resolves db/migrations relative to the package (../../../db), so the
# SQL must ship in the image for a deploy to bootstrap the schema without mounting
# the repo:  docker compose run --rm unicare-terminology \
#              python -m unicare_terminology.cli.migrate
COPY db /app/db
RUN pip install --no-cache-dir . 'psycopg[binary]>=3.2' 'asyncpg>=0.30' 'httpx>=0.27'
EXPOSE 8080
CMD ["uvicorn", "unicare_terminology.api:app", "--host", "0.0.0.0", "--port", "8080"]
