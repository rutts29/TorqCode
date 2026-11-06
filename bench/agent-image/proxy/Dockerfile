# fleet-bench-proxy: the only way out of the agents' internal network.
#   docker build -t fleet-bench-proxy:dev bench/agent-image/proxy/
FROM python:3.13.16-slim@sha256:cf50a4f6ac4f026458b08d5222023d700ac806410dff5e9ca8728fa44f2b850f
COPY proxy.py /opt/proxy.py
ENTRYPOINT ["python", "/opt/proxy.py"]
