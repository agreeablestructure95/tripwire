# Runs on Hugging Face Spaces (Docker SDK) or any container host, CPU only.
FROM python:3.11-slim
RUN useradd -m -u 1000 user
WORKDIR /home/user/app
COPY pyproject.toml README.md ./
COPY src src
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir ".[app]"
COPY app app
COPY models models
RUN chown -R user /home/user/app
USER user
ENV HF_HOME=/home/user/.cache/huggingface TRIPWIRE_MODEL_DIR=/home/user/app/models OMP_NUM_THREADS=2
# fetch the encoder at build time so the first request is fast
RUN python -c "from tripwire.detector import Embedder; Embedder()"
EXPOSE 7860
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "7860"]
