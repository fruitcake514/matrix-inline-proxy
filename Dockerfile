FROM python:3.12-slim

WORKDIR /app

COPY . .

# Configuration is provided through environment variables:
#   MATRIX_HOMESERVER  (default https://continuwuity.org)
#   MATRIX_ACCESS_TOKEN (required)
#   MATRIX_USER_ID     (optional)
CMD ["python3", "main.py"]
