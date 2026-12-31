FROM agentkit-prod-public-cn-beijing.cr.volces.com/template/hello_world@sha256:fe855ab96d094b37f9b09fbc701fd3d00066dd12825c18e85f65555f16babe70
RUN python -m pip install --no-cache-dir --index-url https://pypi.org/simple volcenginesdk-core==5.0.59
COPY runtime_model_key.py /app/runtime_model_key.py
COPY agent/app.py agent/managed_app.py agent/model_evidence.py /app/
COPY runtime/model_key_bootstrap.py /app/model_key_bootstrap.py
CMD ["python", "/app/model_key_bootstrap.py"]
