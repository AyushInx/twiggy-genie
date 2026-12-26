FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080 TWIGGY_DB=/data/twiggy.db PUBLIC_DEMO=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py *.md index.html ./
COPY data/ ./data/
RUN mkdir /data && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin twiggy && chown -R twiggy:twiggy /data /app
USER twiggy
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.getenv('PORT','8080')+'/healthz',timeout=3).close()"
CMD ["python", "entrypoint.py"]
