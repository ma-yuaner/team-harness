FROM python:3.12-slim
RUN mkdir -p /app/data && chown -R 10001:10001 /app
WORKDIR /app
COPY team_harness team_harness
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python", "-m", "team_harness", "--host", "0.0.0.0"]
