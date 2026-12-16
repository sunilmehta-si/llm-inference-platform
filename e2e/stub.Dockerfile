# The stub engine, started the way the vLLM image is: the chart's args follow the entry point.
ARG PYTHON
FROM ${PYTHON}
COPY scripts/stub_engine.py e2e/client.py /
ENTRYPOINT ["python", "-u", "/stub_engine.py"]
