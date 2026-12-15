# Filestead Sign ExApp image. Everything is baked in at build time - zero
# runtime downloads (the exact failure mode that breaks LibreSign in
# hardened Nextcloud environments).

# ---- stage 1: build the SPA -------------------------------------------------
FROM node:22-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
COPY frontend/scripts/patch-pdf-elements.mjs scripts/patch-pdf-elements.mjs
RUN npm ci --no-fund --no-audit
COPY frontend/ ./
RUN npm run build

# ---- stage 2: runtime -------------------------------------------------------
FROM python:3.12-slim
WORKDIR /app
COPY backend/ backend/
# -c pins the exact versions this release was verified against. pyproject's
# open ranges keep development and packaging flexible; the image must not
# drift, least of all in pyHanko/cryptography/pypdf, which decide what a
# signature looks like and whether an existing one still validates.
RUN python -m pip install --no-cache-dir --upgrade pip==26.2.1 \
    && pip install --no-cache-dir -c backend/constraints.txt ./backend
COPY --from=frontend /build/dist frontend/dist

# The app needs no privileges: it listens on one port and owns one volume.
# As root, a container escape starts as root - and the CA private key lives
# in that volume. The UID is fixed so an existing bind-mounted /data can be
# chowned to a known owner when upgrading from an earlier image.
# Not --system: that reserves uids below SYS_UID_MAX (999) and warns on an
# explicit 10001. The fixed uid matters more than the system flag.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin filestead_sign \
    && mkdir -p /data \
    && chmod 0700 /data \
    && chown -R filestead_sign:filestead_sign /data
USER filestead_sign

ENV FILESTEAD_SIGN_DATA_DIR=/data \
    APP_HOST=0.0.0.0 \
    APP_PORT=23000
VOLUME /data
EXPOSE 23000
CMD ["python", "backend/main.py"]
