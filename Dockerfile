FROM python:3.15.2-alpine@sha256:5958ff510401d845cd39ae2c4a56503425026b4a9b344d86df5454918adbee79
RUN addgroup -S app && adduser -S app -G app
WORKDIR /app
COPY --chown=app:app src ./
RUN pip3 install --no-cache-dir -r requirements.txt
ENV HEALTH_PORT=8080
ENV PYTHONDONTWRITEBYTECODE=1
USER app
CMD [ "python", "app.py"]
