#!/bin/sh
set -eu

shutdown() {
  wg-quick down wg0 || true
  exit 0
}

trap shutdown TERM INT

wg-quick up wg0

sleep infinity &
wait $!
