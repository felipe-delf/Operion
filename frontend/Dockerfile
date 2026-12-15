# Build stage
FROM node:20-alpine as build-stage

WORKDIR /app

# Install dependencies
COPY package*.json ./
RUN npm install

# Copy source code and build
COPY . .
RUN npm run build

# Production stage
FROM nginx:alpine as production-stage

# Copy built assets from build-stage
COPY --from=build-stage /app/dist /usr/share/nginx/html

# Proxy /api and MeshCentral HTTP/WebSocket routes to the backend container.
RUN printf '%s\n' \
    'map $http_upgrade $connection_upgrade {' \
    '    default upgrade;' \
    '    "" close;' \
    '}' \
    'server {' \
    '    listen 80;' \
    '    server_name _;' \
    '    location ~ ^/(api|lojas|scripts|execucoes|agentes|broadcast)(/|$) {' \
    '        proxy_pass http://backend:8080;' \
    '        proxy_http_version 1.1;' \
    '        proxy_set_header Upgrade $http_upgrade;' \
    '        proxy_set_header Connection $connection_upgrade;' \
    '        proxy_set_header Host $host;' \
    '        proxy_set_header X-Real-IP $remote_addr;' \
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;' \
    '        proxy_set_header X-Forwarded-Proto $scheme;' \
    '        proxy_read_timeout 3600s;' \
    '        proxy_send_timeout 3600s;' \
    '    }' \
    '    location ~ (control|meshrelay|mstscrelay|sshrelay|webrelay|mstsc/relay)\.ashx$ {' \
    '        proxy_pass http://backend:8080;' \
    '        proxy_http_version 1.1;' \
    '        proxy_set_header Upgrade $http_upgrade;' \
    '        proxy_set_header Connection $connection_upgrade;' \
    '        proxy_set_header Host $host;' \
    '        proxy_set_header X-Real-IP $remote_addr;' \
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;' \
    '        proxy_set_header X-Forwarded-Proto $scheme;' \
    '        proxy_read_timeout 3600s;' \
    '        proxy_send_timeout 3600s;' \
    '    }' \
    '    location /assets/ {' \
    '        root /usr/share/nginx/html;' \
    '        try_files $uri =404;' \
    '        add_header Cache-Control "public, max-age=31536000, immutable";' \
    '    }' \
    '    location = /index.html {' \
    '        root /usr/share/nginx/html;' \
    '        add_header Cache-Control "no-cache, no-store, must-revalidate";' \
    '    }' \
    '    location / {' \
    '        root /usr/share/nginx/html;' \
    '        index index.html index.htm;' \
    '        try_files $uri $uri/ /index.html;' \
    '        add_header Cache-Control "no-cache";' \
    '    }' \
    '}' > /etc/nginx/conf.d/default.conf

EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
