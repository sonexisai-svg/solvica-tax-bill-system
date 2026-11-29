# SOLVICA GROUP — Tax File Bill System
FROM python:3.11-slim

WORKDIR /app

# Copy application files
COPY server.py ./
COPY index.html ./

# The app listens on port 8000
EXPOSE 8000

# Run the server
CMD ["python3", "server.py"]
