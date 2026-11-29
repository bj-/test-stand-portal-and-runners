# syntax=docker/dockerfile:1
# Build context: a clean, exported application revision (not this recipe directory).
ARG NODE_IMAGE=node:26-alpine
FROM ${NODE_IMAGE} AS dependencies
ARG PNPM_VERSION=11.11.0
ARG NPM_REGISTRY_SCOPE=
ARG NPM_REGISTRY_URL=
RUN apk add --no-cache libatomic && npm install --global --no-fund --no-audit pnpm@${PNPM_VERSION}
RUN if [ -n "${NPM_REGISTRY_URL}" ]; then npm config set "${NPM_REGISTRY_SCOPE:+${NPM_REGISTRY_SCOPE}:}registry" "${NPM_REGISTRY_URL}"; fi
WORKDIR /src
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml* ./
RUN --mount=type=secret,id=npmrc,target=/root/.npmrc pnpm install --frozen-lockfile

FROM dependencies AS builder
ARG BUILD_SCRIPT=build
COPY . .
RUN pnpm run "${BUILD_SCRIPT}"

FROM dependencies AS production-dependencies
RUN --mount=type=secret,id=npmrc,target=/root/.npmrc pnpm install --frozen-lockfile --prod --no-optional

FROM ${NODE_IMAGE} AS runtime
RUN apk add --no-cache libatomic
ENV TZ=UTC PORT=3000 NODE_ENV=production
WORKDIR /app
COPY --from=builder --chown=node:node /src/package.json ./
COPY --from=builder --chown=node:node /src/dist ./dist
COPY --from=production-dependencies --chown=node:node /src/node_modules ./node_modules
USER node
CMD ["node", "dist/main"]
