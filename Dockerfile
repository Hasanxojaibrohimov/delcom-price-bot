FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PORT=8080
COPY northflank_standby.py /app/northflank_standby.py
USER 65534:65534
EXPOSE 8080
CMD ["python", "/app/northflank_standby.py"]
