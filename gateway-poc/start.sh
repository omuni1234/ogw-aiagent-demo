#!/bin/sh
set -eu
# Resolve the installation directory even when called outside the unpacked tree.
poc_root=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd)
cd "$poc_root"
exec "$poc_root/bin/poc-python" -m app.launch
