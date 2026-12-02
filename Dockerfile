# PyMongo has no official musllinux wheel for this version. Build only the
# inspected sdist; no compiler or build tool is copied into the final runtime.
FROM python:3.13-alpine@sha256:1e1f6334529d1fb26a2ef619d7cffb30a7c7d7cc1cc7338ebee283a58d1aeaca AS mongodb-driver
WORKDIR /build
COPY docker/mongodb/*.txt ./
RUN python -c "import platform; assert platform.machine() == 'x86_64', 'Mongo driver lock requires x86_64'" && \
    pip install --no-cache-dir --only-binary=:all: --require-hashes -r build-tools.txt && \
    pip check && \
    pip download --no-cache-dir --no-deps --no-build-isolation --no-binary=:all: --require-hashes -r source.txt --dest /sources && \
    pip download --no-cache-dir --only-binary=:all: --require-hashes -r dns.txt --dest /wheels
RUN --network=none NO_EXT=1 SOURCE_DATE_EPOCH=1760000000 PYTHONHASHSEED=0 TZ=UTC \
    pip wheel --no-cache-dir --no-index --no-deps --no-build-isolation --wheel-dir=/wheels /sources/pymongo-4.19.0.tar.gz

FROM python:3.13-alpine@sha256:1e1f6334529d1fb26a2ef619d7cffb30a7c7d7cc1cc7338ebee283a58d1aeaca AS python-runtime
COPY docker/python-runtime.txt /tmp/python-runtime.txt
COPY docker/mongodb/runtime.txt /tmp/mongodb-runtime.txt
COPY --from=mongodb-driver /wheels /tmp/mongodb-wheels
RUN pip install --no-cache-dir --no-compile --only-binary=:all: --require-hashes -r /tmp/python-runtime.txt && \
    pip install --no-cache-dir --no-compile --no-index --find-links=/tmp/mongodb-wheels --only-binary=:all: --require-hashes -r /tmp/mongodb-runtime.txt && \
    pip check && \
    rm -rf /tmp/mongodb-wheels /usr/local/lib/python3.13/sqlite3 /usr/local/lib/python3.13/lib-dynload/_sqlite3*.so

FROM alpine:3.24@sha256:3f4d6b32e26703c6082839234f43769d5046b3ac7c910033911d1e71d8cd630a AS alpine-packages
COPY docker/alpine-runtime/ /locks/
RUN arch="$(apk --print-arch)" && lock="/locks/$arch.sha256" && test -s "$lock" && \
    mkdir /apk && cd /apk && \
    while read -r checksum package; do \
        wget -q -O "$package" "https://dl-cdn.alpinelinux.org/alpine/v3.24/main/$arch/$package" || exit 1; \
    done < "$lock" && \
    sha256sum -c "$lock"

FROM alpine:3.24@sha256:3f4d6b32e26703c6082839234f43769d5046b3ac7c910033911d1e71d8cd630a
ENV PATH=/usr/local/bin:$PATH LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# The runtime retains APK's installed database and a locked service account.
RUN --network=none --mount=type=bind,from=alpine-packages,source=/apk,target=/apk \
    apk --repositories-file /dev/null add --no-cache /apk/*.apk && \
    addgroup -S -g 10001 cinevault && adduser -S -D -u 10001 -G cinevault cinevault && \
    sed -i '/^cinevault:!:/s/^cinevault:!:[0-9][0-9]*:/cinevault:!:20370:/' /etc/shadow && \
    grep -q '^cinevault:!:20370:' /etc/shadow && \
    rm -f /var/log/apk.log && \
    mkdir /data && chown 10001:10001 /data
COPY --from=python-runtime /usr/local /usr/local
WORKDIR /srv/cinevault
ENV DATA_FILE=/data/films.json
COPY --chown=10001:10001 app ./app
COPY --chown=10001:10001 wsgi.py ./
COPY --chown=10001:10001 schemas ./schemas
COPY docker/mongodb/notices /usr/share/licenses/cinevault-mongodb
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1
CMD ["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:8000", "--workers", "2", "--error-logfile", "-", "wsgi:app"]
