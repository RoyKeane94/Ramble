#!/bin/sh
set -eu

python manage.py migrate --noinput
python manage.py collectstatic --noinput
# Idempotent sweep for missed App Store expiry notifications.
(
  while true; do
    python manage.py expire_apple_access || echo "Apple expiry sweep failed" >&2
    sleep 300
  done
) &
exec gunicorn config.wsgi:application \
  --bind "0.0.0.0:${PORT:-8000}" \
  --workers "${WEB_CONCURRENCY:-2}" \
  --timeout 180 \
  --access-logfile - \
  --error-logfile -
