FROM agentkit-prod-public-cn-beijing.cr.volces.com/template/hello_world@sha256:fe855ab96d094b37f9b09fbc701fd3d00066dd12825c18e85f65555f16babe70
WORKDIR /app
COPY runtime-wheels.json runtime_wheels.py /app/
RUN --mount=type=bind,source=.,target=/tmp/build-inputs \
    python /app/runtime_wheels.py /app/runtime-wheels.json /tmp/build-inputs/wheelhouse
COPY hosted_app.py hosted_logic.py openviking_client.py oidc_app.py blueprint_oidc.py agent.py /app/
COPY fixtures/faq.json /app/fixtures/faq.json
CMD ["python", "/app/hosted_app.py"]
