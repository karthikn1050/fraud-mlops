FROM python:3.11-slim
RUN pip install --no-cache-dir feast pyarrow pandas scikit-learn
COPY . /app/feature_store
WORKDIR /app/feature_store
