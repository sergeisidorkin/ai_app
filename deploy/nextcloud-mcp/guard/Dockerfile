# Thin policy proxy. Does not copy or modify nextcloud-mcp-server sources.
FROM python:3.12-alpine

RUN adduser -D -H -u 1000 guard
WORKDIR /app
COPY app.py office_edit.py office_create.py /app/
USER 1000:1000
EXPOSE 4050
ENV MCP_GUARD_LISTEN_HOST=0.0.0.0 \
    MCP_GUARD_LISTEN_PORT=4050
HEALTHCHECK --interval=15s --timeout=3s --retries=5 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4050/health')"
CMD ["python3", "/app/app.py"]
