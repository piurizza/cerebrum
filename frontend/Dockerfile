# The build stage's output is static JS/CSS/HTML, identical for every CPU
# architecture, so it runs natively on the build machine even when the image
# is built for another one (the release builds arm64 too), not under emulation.
FROM --platform=$BUILDPLATFORM node:22-alpine AS build
WORKDIR /app

COPY package.json package-lock.json ./
# The cache mount keeps npm's downloaded tarballs between builds, so a
# rebuild after a lockfile change only fetches what changed.
RUN --mount=type=cache,target=/root/.npm npm ci

COPY . .
RUN npm run build

FROM nginx:alpine
# openssl CLI (not bundled with nginx:alpine by default -- only the shared
# libs nginx itself links against are) is needed by docker-entrypoint.sh to
# generate a self-signed cert for offline mode's HTTPS listener (KD4/U1).
RUN apk add --no-cache openssl
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY nginx-locations.conf /etc/nginx/nginx-locations.conf
COPY nginx-api.conf /etc/nginx/cerebrum-api.conf
COPY nginx-common-headers.conf /etc/nginx/cerebrum-common-headers.conf
COPY nginx-headers.conf /etc/nginx/cerebrum-headers.template
COPY docker-entrypoint.sh /docker-entrypoint.d/../cerebrum-entrypoint.sh
RUN chmod +x /cerebrum-entrypoint.sh \
    && echo "client_max_body_size 11m;" > /etc/nginx/cerebrum-upload.conf \
    && printf '%s\n' \
        "resolver 127.0.0.11 valid=5s;" \
        "upstream cerebrum_backend {" \
        "    zone cerebrum_backend 64k;" \
        "    server backend:8000 resolve;" \
        "    keepalive 64;" \
        "}" > /etc/nginx/cerebrum-backend.conf \
    && printf '%s\n' \
        'map "" $cerebrum_client { default ""; }' \
        'limit_req_zone $cerebrum_client zone=cerebrum_sign_in:1m rate=1r/s;' \
        'limit_req_zone $cerebrum_client zone=cerebrum_api:1m rate=1r/s;' \
        > /etc/nginx/cerebrum-limits.conf \
    && echo 'map "" $cerebrum_hsts { default ""; }' > /etc/nginx/cerebrum-hsts.conf \
    && sed "s|__REMOTE_IMAGES__||" /etc/nginx/cerebrum-headers.template \
        > /etc/nginx/cerebrum-headers.conf

EXPOSE 80 443
ENTRYPOINT ["/cerebrum-entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
