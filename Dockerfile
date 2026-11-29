FROM python:3.11-slim

WORKDIR /app

COPY server.py core.py app.py index.html logo.png ./

EXPOSE 8000

CMD ["python3", "server.py"]
