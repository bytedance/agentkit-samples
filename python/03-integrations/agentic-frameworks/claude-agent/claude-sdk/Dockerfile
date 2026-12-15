FROM agentkit-prod-public-cn-beijing.cr.volces.com/base/py-simple:python3.12-bookworm-slim-latest

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --index-url https://pypi.org/simple -r requirements.txt
COPY agent.py ./

RUN useradd --create-home --uid 1000 runtime
USER runtime
ENV HOME=/home/runtime

EXPOSE 8000
CMD ["python", "agent.py"]
