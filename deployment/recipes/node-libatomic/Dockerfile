# Overlay for Alpine Node images whose runtime does not include libatomic.
ARG BASE
FROM ${BASE}
USER root
RUN apk add --no-cache libatomic
USER node
