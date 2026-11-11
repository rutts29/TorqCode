# fleet-verifier:repo, the checker for a project with its own venv and pytest (verifier/README.md).
#   docker build -t fleet-bench-base:dev -f bench/workloads/tools/Dockerfile.base bench/workloads/tools
#   docker build -f verifier/repo/Dockerfile -t fleet-verifier:repo verifier/
# The gate's base image, so the same Python as the venv and git and uv on PATH. It has no pytest of its own:
# with nothing in the image's site-packages, the launcher's order gives the project's pytest from /deps.
FROM fleet-bench-base:dev
RUN pip uninstall -y -q --disable-pip-version-check pip \
 && rm -rf /root/.cache \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin fleet \
 && useradd --uid 10002 --no-create-home --shell /usr/sbin/nologin fleet-runner \
 && mkdir -m 1777 /work \
 && rmdir /workspace && ln -s /work/.fleet-workspace /workspace \
 && ln -s /deps/.fleet-venv /opt/venv
# The gate's layout, which the venv was synced for: the tree at /workspace (the editable installs' .pth files in /deps
# name /workspace/...) and the venv at /opt/venv (its scripts' #! lines). A test's child process whose environment a
# client scrubbed (MCP's stdio client keeps PATH and HOME only) finds the tree and the scripts only through these
# paths. /workspace is a link the reporter points at each tree before its run (FLEET_TREE_LINK, runner.run_pytest);
# /opt/venv is the venv shell build-deps.sh writes into /deps, with the venv's bin/ (monty, fastmcp, ...).
ENV FLEET_TREE_LINK=/work/.fleet-workspace
COPY fleet_verifier /fleet/fleet_verifier
COPY pytest.ini /fleet/pytest.ini
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONNOUSERSITE=1 PYTHONPATH=/fleet FLEET_REQUIRE_ISOLATION=1
# The checker is the reporter (uid 10001) and runs pytest as uid 10002 (fleet_verifier/isolation.py). That split needs
# the container started as root with only SETUID, SETGID and KILL, under --init (internal/verify containerArgs).
# The default user stays 10001, so a run without those flags refuses to start instead of running unsplit.
USER 10001
WORKDIR /work
ENTRYPOINT ["python", "-s", "-P", "-m", "fleet_verifier"]
