# Container image for the stand-in "existing agent". Not yet built or run against
# a managed Runtime: the accepted artifact form is still unknown (ADR-0004).
FROM python:3.12-slim
WORKDIR /app
COPY app.py .
ENV PORT=8080
EXPOSE 8080
USER nobody
CMD ["python3", "app.py"]
