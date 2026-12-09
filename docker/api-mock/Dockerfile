FROM python:3.12-slim
WORKDIR /app
COPY server.py /app/server.py
EXPOSE 8090
HEALTHCHECK --interval=5s --timeout=3s --retries=20 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=2).read()"
CMD ["python", "/app/server.py"]
