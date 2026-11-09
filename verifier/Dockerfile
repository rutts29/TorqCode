# fleet-verifier: the container fleetd launches per landing candidate.
#   docker build -t fleet-verifier:dev verifier/                       (checker image, default target)
#   docker build --target deps -t fleet-verifier-deps:dev verifier/    (networked dependency-build image)
FROM python:3.12-slim@sha256:4840d514c583a4d3d8cad3940e68dee6f0f6f3635c12fcd0a3d74c21a5b93a54 AS checker
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --no-deps -r /tmp/requirements.txt \
 && pip uninstall -y pip >/dev/null && rm -rf /tmp/requirements.txt /root/.cache \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin fleet \
 && useradd --uid 10002 --no-create-home --shell /usr/sbin/nologin fleet-runner \
 && mkdir -m 1777 /work
COPY fleet_verifier /fleet/fleet_verifier
COPY pytest.ini /fleet/pytest.ini
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONNOUSERSITE=1 PYTHONPATH=/fleet FLEET_REQUIRE_ISOLATION=1
# The checker is the reporter (uid 10001) and runs pytest as uid 10002 (fleet_verifier/isolation.py). That split needs
# the container started as root with only SETUID, SETGID and KILL, under --init (internal/verify containerArgs).
# The default user stays 10001, so a run without those flags refuses to start instead of running unsplit.
USER 10001
WORKDIR /work
ENTRYPOINT ["python", "-s", "-P", "-m", "fleet_verifier"]

# deps stage: same Python plus uv, used only by build-deps.sh (with network).
FROM checker AS deps
USER root
COPY --from=ghcr.io/astral-sh/uv@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /usr/local/bin/uv
ENTRYPOINT ["python", "-s", "-P", "-m", "fleet_verifier.reqs"]

# final stage: so a plain `docker build` yields the checker image, not the deps image.
FROM checker
