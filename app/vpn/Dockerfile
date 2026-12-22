FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
ARG UPGRADE_DATE
RUN apk upgrade --no-cache \
  && apk add --no-cache \
  wireguard-tools=1.0.20260223-r1 \
  bash=5.3.9-r2 \
  nftables=1.1.7-r1

COPY entrypoint.sh /usr/local/bin/entrypoint.sh

EXPOSE 51820/udp

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
