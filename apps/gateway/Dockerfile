# Build context is the repository root, because npm workspaces resolve from the
# root package-lock.json:
#   docker build -f apps/gateway/Dockerfile .
FROM node:24-alpine AS build

WORKDIR /app

# Manifests first, so dependencies are cached across source edits.
COPY package.json package-lock.json ./
COPY apps/gateway/package.json ./apps/gateway/
RUN npm ci --include-workspace-root --workspace apps/gateway

COPY tsconfig.base.json ./
COPY apps/gateway ./apps/gateway
RUN npm run build --workspace apps/gateway

FROM node:24-alpine AS runtime

ENV NODE_ENV=production
WORKDIR /app

COPY package.json package-lock.json ./
COPY apps/gateway/package.json ./apps/gateway/
RUN npm ci --omit=dev --include-workspace-root --workspace apps/gateway \
    && npm cache clean --force

COPY --from=build /app/apps/gateway/dist ./apps/gateway/dist

# node:alpine ships an unprivileged `node` user.
USER node

EXPOSE 3000
CMD ["node", "apps/gateway/dist/index.js"]
