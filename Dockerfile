FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Configuration is provided through environment variables:
#   MATRIX_HOMESERVER      (default https://continuwuity.org, resolved via well-known)
#   MATRIX_ACCESS_TOKEN    (required, token for the plugin's dedicated device)
#   MATRIX_USER_ID         (optional; discovered via whoami)
#   MATRIX_ROOMS           (optional comma-separated room IDs)
#   MATRIX_EMBED_ROOM      (optional private room ID for embeds; may be encrypted)
#   MATRIX_EMBED_ROOM_NAME (optional, default "Video embeds")
#   MATRIX_POLL_INTERVAL   (optional, default 5 seconds)
#   MATRIX_STORE_PATH      (optional, default ./matrix-store; mount a volume here)
#   MATRIX_CRYPTO_KEY      (optional, passphrase for the E2EE crypto store)
CMD ["python3", "main.py"]
