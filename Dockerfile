# Control-plane API + dashboard
FROM python:3.12-slim
WORKDIR /app
COPY api/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY api ./api
USER 65534
EXPOSE 8080
CMD ["gunicorn", "-b", "0.0.0.0:8080", "--threads", "8", "--timeout", "60", "api.server:create_app()"]
