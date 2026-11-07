# fleet-verifier:repo, the checker for a project with its own venv and pytest (verifier/README.md).
#   docker build -t fleet-bench-base:dev -f bench/workloads/tools/Dockerfile.base bench/workloads/tools
#   docker build -f verifier/repo/Dockerfile -t fleet-verifier:repo verifier/
# The gate's base image, so the same Python as the venv and git and uv on PATH. It has no pytest of its own:
# with nothing in the image's site-packages, the launcher's order gives the project's pytest from /deps.
FROM fleet-bench-base:dev
RUN pip uninstall -y -q --disable-pip-version-check pip \
 && rm -rf /root/.cache \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin fleet \
 && mkdir -m 1777 /work
COPY fleet_verifier /fleet/fleet_verifier
COPY pytest.ini /fleet/pytest.ini
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONNOUSERSITE=1 PYTHONPATH=/fleet
USER 10001
WORKDIR /work
ENTRYPOINT ["python", "-s", "-P", "-m", "fleet_verifier"]
