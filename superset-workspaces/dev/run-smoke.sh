#!/bin/sh
# Bootstrap (db upgrade, admin user, roles) then run the web server.
set -e
# FAB LDAP auth needs python-ldap; the 6.1.0 image ships no wheel, so it is
# compiled here on first start (survives restarts; recompiles on recreate).
pip install --no-cache-dir python-ldap >/dev/null 2>&1 || true
/app/docker/docker-init.sh
exec /app/docker/entrypoints/run-server.sh
