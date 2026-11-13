FROM python:3.12-slim

COPY requirements.txt /tmp/jupyter-requirements.txt
RUN pip install --no-cache-dir -r /tmp/jupyter-requirements.txt

RUN useradd --create-home --uid 1000 modeler \
    && install -d -o modeler -g modeler /home/modeler/work
WORKDIR /home/modeler/work
COPY --chown=modeler:modeler next_day_return.ipynb ./
USER modeler

EXPOSE 8888
CMD ["jupyter", "lab", "--ip=0.0.0.0", "--port=8888", "--no-browser", "--ServerApp.root_dir=/home/modeler/work"]
