FROM python:3.11.14-slim-bookworm
WORKDIR /work
RUN pip install --no-cache-dir uv==0.10.2
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --python /usr/local/bin/python
ENV PATH="/work/.venv/bin:$PATH" PYTHONUNBUFFERED=1
COPY nimbus nimbus
COPY data data
COPY tests tests
COPY configs configs
COPY scripts scripts
COPY tools tools
CMD ["uvicorn", "nimbus.api:app", "--host", "0.0.0.0", "--port", "8180", "--no-access-log"]
