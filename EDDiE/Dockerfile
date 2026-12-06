# EDDiE v0.1.3 (EDD-036) — minimal immutable application image.
# Built by the ADMINISTRATOR per ops/ADMIN_BOUNDARY.md; the EDDiE agent
# never builds or runs containers. Runtime needs: Python 3.11+ stdlib
# only (no third-party dependencies). Build needs network only to pull
# the base image; runtime runs with --network none.
#
# EDD-036 corrections versus v0.1.2:
#   * `COPY .` replaced by explicit, enumerated application inclusion
#   * deny-all .dockerignore (context cannot leak Git/DBs/reports/keys)
#   * scripts/build_image.sh produces a build manifest + immutable
#     image ID; the gateway policy pins the image by DIGEST, never by
#     mutable tag
FROM python:3.12-slim

# uid/gid MUST match the gateway policy run_user for the dataset
RUN groupadd --gid 10001 eddie \
 && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin eddie

# explicit inclusion only — adding a directory to the app requires a
# review change HERE (and it must also pass the deny-all .dockerignore)
COPY --chown=eddie:eddie eddie/ /opt/eddie/eddie/
COPY --chown=eddie:eddie schema/ /opt/eddie/schema/

WORKDIR /app
USER eddie
ENV PYTHONUNBUFFERED=1 HOME=/home/eddie PYTHONPATH=/opt/eddie

ENTRYPOINT ["python3", "-m", "eddie.cli"]
CMD ["--help"]
