FROM python:3.11-slim
WORKDIR /app
COPY predict/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY predict/predict.py predict/retrain.py .
CMD ["python", "-u", "predict.py"]
