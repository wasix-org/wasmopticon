#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/../../../.." && pwd)
docker_cmd=${DOCKER_CMD:-docker}
read -r -a docker_args <<< "$docker_cmd"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

mkdir -p "$tmp/sws" "$tmp/flask/src" "$tmp/fastify"
cp -R "$root/static/static-web-server/site" "$tmp/sws/site"
cp "$root/static/static-web-server/sws.toml" "$tmp/sws/sws.toml"
asset=static-web-server-v2.44.0-x86_64-unknown-linux-musl.tar.gz
curl -fsSL "https://github.com/static-web-server/static-web-server/releases/download/v2.44.0/$asset" -o "$tmp/sws/$asset"
echo "804bc0c31c78385ac04e9a36f3c2aa3d3170eb77d66807c2a1660c56b2026bb1  $tmp/sws/$asset" | sha256sum -c -
tar -xzf "$tmp/sws/$asset" -C "$tmp/sws"
cat > "$tmp/sws/Dockerfile" <<'EOF'
FROM alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc
COPY static-web-server-v2.44.0-x86_64-unknown-linux-musl/static-web-server /usr/local/bin/static-web-server
COPY site /site
COPY sws.toml /sws.toml
ENV SERVER_HOST=0.0.0.0 SERVER_PORT=8080 SERVER_ROOT=/site SERVER_CONFIG_FILE=/sws.toml
CMD ["static-web-server"]
EOF

cp "$root/python/flask-starter-suite/src/main.py" "$tmp/flask/src/main.py"
cp "$root/python/flask-starter-suite/serve.py" "$tmp/flask/serve.py"
cat > "$tmp/flask/Dockerfile" <<'EOF'
FROM python:3.12-alpine@sha256:bc21b0346f531d55bcf3759f1f03df668fa0f0ba6bb1f5fa50f395f9dd680ea7
WORKDIR /app
RUN pip install --no-cache-dir Flask==3.1.2 Werkzeug==3.1.9 Jinja2==3.1.6 MarkupSafe==3.0.4 itsdangerous==2.2.0 click==8.5.1 blinker==1.9.0
COPY src /app/src
COPY serve.py /app/serve.py
ENV HOST=0.0.0.0 PORT=8080
CMD ["python","serve.py"]
EOF

cp "$root/javascript/fastify-edgejs/server.js" "$tmp/fastify/server.js"
cp "$root/javascript/fastify-edgejs/package.json" "$tmp/fastify/package.json"
cp "$root/javascript/fastify-edgejs/package-lock.json" "$tmp/fastify/package-lock.json"
cat > "$tmp/fastify/Dockerfile" <<'EOF'
FROM node:20-alpine@sha256:fb4cd12c85ee03686f6af5362a0b0d56d50c58a04632e6c0fb8363f609372293
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund
COPY server.js ./
ENV HOST=0.0.0.0
CMD ["node","server.js"]
EOF

for kind in sws flask fastify; do
  "${docker_args[@]}" build -q -t "wasmopticon-density-$kind:local" "$tmp/$kind"
done
"${docker_args[@]}" pull 'php:8.4-alpine@sha256:27dfa2ee8fca616cd19da27b5e14393f0345e531a258d19182fbb0534b17353f'
