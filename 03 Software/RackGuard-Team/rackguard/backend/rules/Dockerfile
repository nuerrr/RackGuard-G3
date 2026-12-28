FROM python:3.11-slim
WORKDIR /app
COPY rules/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY rules/rules.py rules/routing.py rules/agent.py rules/procedures.py telemetry.py .
CMD ["python", "-u", "rules.py"]
