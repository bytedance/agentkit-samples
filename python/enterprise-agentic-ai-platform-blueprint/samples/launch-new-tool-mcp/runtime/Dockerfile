FROM agentkit-prod-public-cn-beijing.cr.volces.com/template/hello_world@sha256:fe855ab96d094b37f9b09fbc701fd3d00066dd12825c18e85f65555f16babe70
WORKDIR /app
ENV VIRTUAL_ENV=/opt/s03
ENV PATH="/opt/s03/bin:${PATH}"
RUN python -m venv /opt/s03
COPY requirements.lock /app/s03-requirements.lock
COPY seed_dependencies.py /app/s03-seed-dependencies.py
RUN /usr/local/bin/python /app/s03-seed-dependencies.py
COPY runtime-wheels.json runtime_wheels.py /app/
RUN --mount=type=bind,source=.,target=/tmp/build-inputs \
    python /app/runtime_wheels.py /app/runtime-wheels.json /tmp/build-inputs/wheelhouse \
    && python /app/s03-seed-dependencies.py --verify \
    && python -m pip check
COPY server.py backend_app.py runtime_app.py launch.py /app/
COPY runtime_model_key.py runtime_mcp_key.py /app/
CMD ["python", "/app/launch.py"]
