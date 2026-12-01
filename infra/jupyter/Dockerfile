FROM python:3.12-slim

COPY infra/jupyter/requirements.txt /tmp/jupyter-requirements.txt
RUN pip install --no-cache-dir -r /tmp/jupyter-requirements.txt

# MLflow inspects Git metadata when starting notebook runs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY its/__init__.py /opt/its/its/__init__.py
COPY its/data_hub /opt/its/its/data_hub
COPY its/modeling /opt/its/its/modeling
COPY its/strategies/__init__.py /opt/its/its/strategies/__init__.py
COPY its/strategies/model_registry.py /opt/its/its/strategies/model_registry.py
COPY jobs /opt/its/jobs
ENV PYTHONPATH=/opt/its

RUN useradd --create-home --uid 1000 modeler \
    && install -d -o modeler -g modeler /home/modeler/work
COPY --chown=modeler:modeler infra/jupyter/*.ipynb /home/modeler/examples/
WORKDIR /home/modeler/work
COPY --chown=modeler:modeler infra/jupyter/next_day_return.ipynb ./
USER modeler

EXPOSE 8888
CMD ["jupyter", "lab", "--ip=0.0.0.0", "--port=8888", "--no-browser", "--ServerApp.root_dir=/home/modeler", "--ServerApp.preferred_dir=/home/modeler/work"]
