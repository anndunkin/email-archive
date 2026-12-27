FROM python:3.13 AS pst
COPY packaging/libpff/build.py /build.py
RUN python /build.py /wheels

FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
COPY --from=pst /wheels /wheels
RUN pip install --no-cache-dir -r requirements.txt && \
    pip install --no-cache-dir --force-reinstall --no-index --find-links /wheels libpff-python
COPY emailarchive ./emailarchive
ENV EMAILARCHIVE_HOME=/data/config EMAILARCHIVE_AUTOCONNECT=home
# Mount your NAS share at /data/store; set EMAILARCHIVE_TOKEN to a long random value.
RUN useradd -m app && mkdir -p /data/config /data/store && chown -R app /data
USER app
EXPOSE 8765
CMD ["python", "-m", "emailarchive", "--host", "0.0.0.0", "--no-browser"]
