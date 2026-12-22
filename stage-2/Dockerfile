FROM python:3.11-slim
WORKDIR /app
COPY server.py .
EXPOSE 8080
ENV PORT=8080
ENV EXPOSURE_DATA_FILE=/app/data/exposure_state.json
CMD ["python3", "server.py"]
