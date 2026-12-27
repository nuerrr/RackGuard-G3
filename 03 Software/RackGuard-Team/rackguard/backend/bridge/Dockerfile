FROM python:3.11-slim
WORKDIR /app
COPY bridge/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bridge/bridge.py telemetry.py .
CMD ["python", "-u", "bridge.py"]
