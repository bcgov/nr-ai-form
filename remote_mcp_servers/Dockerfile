FROM python:3.13-slim
RUN pip install --no-cache-dir uv
WORKDIR /app
# Dependencies first, so code changes reuse the cached dependency layer.
# uv.lock is gitignored repo-wide, so resolve from the pins in pyproject.toml.
COPY pyproject.toml .python-version ./
RUN uv sync --no-dev
COPY . .
ENV PATH="/app/.venv/bin:$PATH" \
    HOST=0.0.0.0 \
    PORT=8004
EXPOSE 8004
CMD ["python", "app.py"]
