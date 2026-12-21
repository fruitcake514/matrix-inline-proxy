FROM python:3.12-slim

WORKDIR /app

COPY . .

# Configuration is provided through environment variables:
#   MATRIX_HOMESERVER      (default https://continuwuity.org, resolved via well-known)
#   MATRIX_ACCESS_TOKEN    (required, token for the operator's account)
#   MATRIX_USER_ID         (optional; discovered via whoami)
#   MATRIX_ROOMS           (optional comma-separated room IDs)
#   MATRIX_EMBED_ROOM      (optional private room ID for embeds)
#   MATRIX_EMBED_ROOM_NAME (optional, default "Video embeds")
#   MATRIX_POLL_INTERVAL   (optional, default 5 seconds)
CMD ["python3", "main.py"]
