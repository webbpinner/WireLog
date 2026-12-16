
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# persistent/ is mounted over this at run time
RUN mkdir -p persistent && DJANGO_SECRET_KEY="build-only-placeholder-not-used-at-runtime" python manage.py collectstatic --noinput

EXPOSE 8000

CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--worker-class", "gthread", "--threads", "8", "wwdb_proj.wsgi:application"]

