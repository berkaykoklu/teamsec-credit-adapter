#!/bin/sh
# The postgres image runs this file once, when the volume is empty.
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -v owner_password="$DB_OWNER_PASSWORD" -v app_password="$DB_APP_PASSWORD" \
  -v db=teamsec -v db_test=teamsec_test -f /deploy/init.sql
