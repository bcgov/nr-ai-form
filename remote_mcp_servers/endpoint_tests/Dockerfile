FROM python:3.13-slim
# The MCP client under test, pinned per service in ../docker-compose.yaml.
ARG CLIENT_PACKAGES
RUN test -n "$CLIENT_PACKAGES" && pip install --no-cache-dir $CLIENT_PACKAGES
WORKDIR /tests
COPY endpoint_tests.py .
CMD ["python", "endpoint_tests.py"]
