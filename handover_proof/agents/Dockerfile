FROM python:3.13-slim
RUN pip install --no-cache-dir pytest==8.4.2
RUN useradd --uid 1000 --create-home agent
USER 1000
WORKDIR /sandbox
