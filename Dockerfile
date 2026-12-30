FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd -g 10001 mvp && useradd -u 10001 -g mvp -M mvp && mkdir /data && chown mvp:mvp /data
COPY mvp /app/mvp
USER mvp
EXPOSE 3000
CMD ["python", "-m", "mvp", "serve"]
