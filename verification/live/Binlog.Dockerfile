# The server-minimal image ships mysqldump but not mysqlbinlog. Extract only the vendor reader.
FROM mysql:8.4 AS rpm-amd64
ADD --checksum=sha256:b9b7547afbe14e7efb6e45a979652789cf436f9932b768cc83007c05bbfb8d9c https://repo.mysql.com/yum/mysql-8.4-community/el/9/x86_64/mysql-community-client-8.4.13.1-1.el9.x86_64.rpm /client.rpm

FROM mysql:8.4 AS rpm-arm64
ADD --checksum=sha256:1975e9e15b808f5aa7214afb71abce5656c3f10e60611bdd923df44db68e0ce8 https://repo.mysql.com/yum/mysql-8.4-community/el/9/aarch64/mysql-community-client-8.4.13.1-1.el9.aarch64.rpm /client.rpm

FROM rpm-${TARGETARCH} AS archive
RUN rpm2cpio /client.rpm > /client.cpio

FROM python:3.13-alpine AS extract
RUN --mount=from=archive,source=/client.cpio,target=/client.cpio cpio -id ./usr/bin/mysqlbinlog < /client.cpio

FROM mysql:8.4
COPY --from=extract /usr/bin/mysqlbinlog /usr/bin/mysqlbinlog
ENTRYPOINT ["mysqlbinlog", "--no-defaults", "--verify-binlog-checksum", "--disable-log-bin"]
