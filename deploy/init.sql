-- Run once by a database administrator.
-- psql -v owner_password=... -v app_password=... -v db=teamsec -v db_test=teamsec_test -f deploy/init.sql
CREATE ROLE teamsec_owner LOGIN PASSWORD :'owner_password';
CREATE ROLE teamsec_app LOGIN PASSWORD :'app_password' NOSUPERUSER NOBYPASSRLS;
CREATE DATABASE :"db" OWNER teamsec_owner;
CREATE DATABASE :"db_test" OWNER teamsec_owner;
