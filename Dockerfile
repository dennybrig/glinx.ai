# EDDiE v0.1.2 — build by the administrator per ops/ADMIN_BOUNDARY.md
# (the EDDiE agent does not build or run containers).
# Runtime needs: Python 3.11+ with stdlib only (EDDiE has no
# third-party dependencies). No network access at runtime (--network
# none in the runner); build needs network only for the base image.
FROM python:3.12-slim

# non-root service user; adjust uid/gid to match the host eddie-svc
RUN useradd --create-home --uid 10001 eddie

WORKDIR /opt/eddie
COPY . /opt/eddie/
RUN chown -R eddie:eddie /opt/eddie

USER eddie
ENV PYTHONUNBUFFERED=1 HOME=/home/eddie

# stdlib-only: the system python3 is the runtime (no venv needed)
ENTRYPOINT ["python3", "-m", "eddie.cli"]
CMD ["--help"]
