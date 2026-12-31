FROM python:3.15-slim AS deps
ENV OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 v4l-utils && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY pyproject.toml .
RUN python -c 'import tomllib; p=tomllib.load(open("pyproject.toml","rb"))["project"]; print(*p["dependencies"],*p["optional-dependencies"]["dev"],sep="\n")' > requirements.txt && pip install --no-cache-dir -r requirements.txt

FROM deps AS test
COPY LICENSE* README.md ./
COPY pyatemctl pyatemctl
COPY tests tests
RUN pip install --no-deps -e . && black --check pyatemctl tests && pylint pyatemctl tests && pysayme check --behaviour
CMD ["pytest", "-n", "auto", "--dist=worksteal"]
