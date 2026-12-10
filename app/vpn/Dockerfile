FROM alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc
RUN apk add --no-cache \
  wireguard-tools=1.0.20260223-r1 \
  bash=5.3.9-r2 \
  nftables=1.1.7-r1

COPY entrypoint.sh /usr/local/bin/entrypoint.sh

EXPOSE 51820/udp

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
