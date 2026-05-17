FROM python:3.11-slim

# Non-root user for Kyverno require-non-root policy
RUN groupadd -g 1000 serving && useradd -u 1000 -g serving -s /bin/sh -m serving

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY health.py export_model.py ./

USER serving

EXPOSE 8080

CMD ["uvicorn", "health:app", "--host", "0.0.0.0", "--port", "8080"]
