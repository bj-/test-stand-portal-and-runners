ARG BASE=python:3.12-bookworm
FROM ${BASE}
USER root
RUN apt-get update -qq && apt-get install -y --no-install-recommends adb && \
    python3 -m venv /opt/test-python && \
    /opt/test-python/bin/python -m pip install --disable-pip-version-check pytest allure-pytest pyyaml \
      'Appium-Python-Client>=5,<6' requests pillow
ENV AGENT_PYTEST_VENV_ROOT=/venvs
RUN mkdir /venvs
ENV AGENT_GIT_MODE=local-results AGENT_WORK=/work AGENT_GIT_TIMEOUT=120 PYTHONUNBUFFERED=1
COPY agent.py /agent/agent.py
COPY android/worker.py /agent/worker.py
ENTRYPOINT ["sh","-ec","ln -sfn /opt/test-python /venvs/${ANDROID_PROJECT:?}; export AGENT_TOKEN=$(cat /run/secrets/token); exec python3 /agent/worker.py"]
