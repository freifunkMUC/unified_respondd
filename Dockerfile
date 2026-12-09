# Container image for running unified-respondd in Docker: the package from this
# checkout in a virtualenv, copied to a slim image that runs as an unprivileged user.
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
# .git is not in the build context, so setuptools-scm gets the version from here.
ARG VERSION=0.0.0.dev0
ENV SETUPTOOLS_SCM_PRETEND_VERSION=${VERSION}
COPY . /src
RUN python -m venv /opt/unified-respondd \
    && /opt/unified-respondd/bin/pip install --no-cache-dir "/src[unifi,omada,uisp]"

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
COPY --from=build /opt/unified-respondd /opt/unified-respondd
USER 65532:65532
ENV UNIFIED_RESPONDD_CONFIG_FILE=/etc/unified-respondd/config.yaml
ENTRYPOINT ["/opt/unified-respondd/bin/unified-respondd"]
