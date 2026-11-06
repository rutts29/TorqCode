# fleet-bench-agent: where every benchmark agent works, in every setup.
#
#   docker build -f bench/agent-image/Dockerfile -t fleet-bench-agent:dev bench/
#
# Python and the test dependencies match bench/tasks (3.13.16, requirements-test.txt). Nothing in
# this image contains Rich: pip vendors a copy and ensurepip ships a wheel of pip, so both go, and
# scan_rich.py fails the build if any copy is left, including inside a wheel or a zip. Claude Code is
# not in the image; the harness mounts the host's pinned binary read-only at /usr/local/bin/claude.
FROM python:3.13.16-slim@sha256:cf50a4f6ac4f026458b08d5222023d700ac806410dff5e9ca8728fa44f2b850f
COPY tasks/requirements-test.txt agent-image/requirements-tools.txt /tmp/req/
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends git ca-certificates >/dev/null \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb \
 && pip install --no-cache-dir --no-deps --disable-pip-version-check -q -r /tmp/req/requirements-test.txt -r /tmp/req/requirements-tools.txt \
 && pip uninstall -y -q --disable-pip-version-check pip \
 && rm -rf /usr/local/lib/python3.13/ensurepip /tmp/req /root/.cache
COPY agent-image/scan_rich.py agent-image/agent_entry.sh agent-image/net_probe.py /opt/bench/
COPY agent-image/bench_slot.py /usr/local/lib/python3.13/site-packages/bench_slot.py
RUN chmod 0555 /opt/bench/agent_entry.sh && python /opt/bench/scan_rich.py /
ENV HOME=/root
WORKDIR /workspace
CMD ["sleep", "infinity"]
