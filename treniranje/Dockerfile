FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY treniranje_tezak_dataset.py treniranje.py

EXPOSE 8000
EXPOSE 29500

CMD ["python", "treniranje.py"]