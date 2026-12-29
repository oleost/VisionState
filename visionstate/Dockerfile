# VisionState — Home Assistant app image (amd64 / aarch64).
# Home Assistant passes BUILD_FROM/BUILD_ARCH/BUILD_VERSION; we use our own base images
# because onnxruntime needs glibc (the default HA base images are Alpine/musl).

FROM node:26-trixie-slim AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.14-slim-trixie
ARG BUILD_VERSION=dev
ARG BUILD_ARCH=amd64
# ORT_DISABLE_TELEMETRY: ONNX Runtime sends telemetry to Microsoft unless it is set (see
# backend/visionstate/__init__.py). MALLOC_ARENA_MAX: glibc gives every thread (streams, model
# runs) memory of its own and keeps it; two arenas held less after a burst of checks (measured).
ENV PYTHONDONTWRITEBYTECODE=1 \
    ORT_DISABLE_TELEMETRY=1 \
    PYTHONUNBUFFERED=1 \
    VISIONSTATE_VERSION=${BUILD_VERSION} \
    VISIONSTATE_FRONTEND=/app/frontend/dist \
    VISIONSTATE_BUNDLED_MODELS=/opt/visionstate/models \
    MALLOC_ARENA_MAX=2

WORKDIR /app/backend
COPY backend/requirements.txt ./
# pip and ensurepip (Python's copy of pip) are removed afterwards: the app never installs anything, and
# scanners report vulnerabilities in the old packages pip carries inside it.
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt \
    && pip uninstall --yes --root-user-action=ignore pip \
    && rm -r /usr/local/lib/python3.*/ensurepip

COPY backend/visionstate ./visionstate
# Bundle the default AI model so the app works offline.
RUN python -m visionstate.backbones /opt/visionstate/models

COPY --from=frontend /src/dist /app/frontend/dist

LABEL io.hass.type="addon" \
      io.hass.version="${BUILD_VERSION}" \
      io.hass.arch="${BUILD_ARCH}" \
      org.opencontainers.image.source="https://github.com/oleost/VisionState" \
      org.opencontainers.image.licenses="Apache-2.0"

EXPOSE 8099
CMD ["python", "-m", "visionstate"]
