# Test-only runtime. The browser and Next.js share loopback on an internal Docker network.
FROM node:24-bookworm-slim
ENV NEXT_TELEMETRY_DISABLED=1 SITE_ID=2 PORT=3000 \
    PROXY_HOST=http://127.0.0.1:3000 SERVER_API_URL=http://apigateway:8000
RUN apt-get update && apt-get install -y --no-install-recommends chromium fonts-nanum \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /browser
RUN npm install --ignore-scripts --no-audit --no-fund --no-save playwright-core@1.56.1
WORKDIR /portal
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY next.config.js i18n.config.js next-env.d.ts tsconfig*.json jest.* ./
COPY public public
COPY server server
COPY src src
COPY test test
RUN npm run build
USER node
CMD ["node_modules/.bin/next", "start", "-H", "127.0.0.1"]
