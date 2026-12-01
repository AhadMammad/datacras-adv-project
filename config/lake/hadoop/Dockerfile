# apache/hadoop is published for amd64 only (runs under emulation on arm64).
# /data must exist and belong to the hadoop user, so the named volumes mounted there
# inherit that ownership; the image itself has no /data.
FROM apache/hadoop:3.4.3
RUN sudo mkdir -p /data && sudo chown hadoop:users /data
