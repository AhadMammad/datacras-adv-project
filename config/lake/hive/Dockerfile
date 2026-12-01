# syntax=docker/dockerfile:1
# Hive 4.0.1 (metastore + HiveServer2) with the PostgreSQL JDBC driver the metastore needs.
FROM apache/hive:4.0.1
ADD --chmod=644 https://repo1.maven.org/maven2/org/postgresql/postgresql/42.7.4/postgresql-42.7.4.jar /opt/hive/lib/postgres.jar
