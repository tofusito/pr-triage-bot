FROM python:3.12-slim
WORKDIR /app
COPY prtriage ./prtriage
RUN useradd --create-home --uid 10001 bot
USER bot
ENV HOST=0.0.0.0 PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK CMD python -c "import os, urllib.request as u; u.urlopen('http://127.0.0.1:' + os.environ['PORT'] + '/healthz', timeout=3)"
CMD ["python", "-m", "prtriage", "serve"]
