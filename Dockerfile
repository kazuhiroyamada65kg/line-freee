FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-jpn && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir pillow
COPY server.py extract.py freee_client.py freee_auth.py token_store.py ./
RUN mkdir -p data/receipts
ENV PORT=8080
EXPOSE 8080
CMD ["python3", "server.py"]
