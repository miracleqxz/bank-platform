#!/usr/bin/env bash
set -euo pipefail

secret() { cat "/run/secrets/$1"; }

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=dbname="$POSTGRES_DB" \
  --set=migrate_pw="$(secret db_migrate_password)" \
  --set=api_pw="$(secret db_api_password)" \
  --set=worker_pw="$(secret db_worker_password)" \
  --set=admin_pw="$(secret db_admin_password)" \
  --set=monitor_pw="$(secret db_monitor_password)" <<'SQL'
CREATE ROLE bank_migrate LOGIN CONNECTION LIMIT 2 PASSWORD :'migrate_pw';
CREATE ROLE bank_api LOGIN CONNECTION LIMIT 15 PASSWORD :'api_pw';
CREATE ROLE bank_worker LOGIN CONNECTION LIMIT 5 PASSWORD :'worker_pw';
CREATE ROLE bank_admin LOGIN CONNECTION LIMIT 10 PASSWORD :'admin_pw';
CREATE ROLE bank_monitor LOGIN CONNECTION LIMIT 3 PASSWORD :'monitor_pw';
GRANT pg_monitor TO bank_monitor;

REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
ALTER DATABASE :"dbname" OWNER TO bank_migrate;
ALTER SCHEMA public OWNER TO bank_migrate;
GRANT CONNECT ON DATABASE :"dbname" TO bank_api, bank_worker, bank_admin, bank_monitor;
GRANT USAGE ON SCHEMA public TO bank_api, bank_worker, bank_admin, bank_monitor;

ALTER DEFAULT PRIVILEGES FOR ROLE bank_migrate IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE ON TABLES TO bank_api;
ALTER DEFAULT PRIVILEGES FOR ROLE bank_migrate IN SCHEMA public
  GRANT SELECT, UPDATE ON TABLES TO bank_worker;
ALTER DEFAULT PRIVILEGES FOR ROLE bank_migrate IN SCHEMA public
  GRANT SELECT ON TABLES TO bank_admin;
SQL
