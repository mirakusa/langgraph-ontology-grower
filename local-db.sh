#!/bin/sh
# ローカルの配布版用。認証文字列は出力しない。
set -eu
umask 077
cd "$(dirname "$0")"
export JAVA_HOME="$PWD/.runtime/java/jdk4py/java-runtime"
db="$PWD/.runtime/neo4j-community-5.26.35"
if [ "$1" = setup ]; then
    test ! -e .env && test ! -e "$db/data/dbms/auth.ini" || exit 1
    .venv/bin/python -c 'import secrets; print("NEO4J_PASSWORD="+secrets.token_hex(24))' > .env
    . ./.env
    cat > "$db/conf/neo4j.conf" <<EOF
server.default_listen_address=127.0.0.1
server.bolt.enabled=true
server.bolt.listen_address=127.0.0.1:17687
server.http.enabled=false
server.https.enabled=false
server.memory.heap.initial_size=256m
server.memory.heap.max_size=512m
server.memory.pagecache.size=128m
dbms.usage_report.enabled=false
EOF
    exec "$db/bin/neo4j-admin" dbms set-initial-password "$NEO4J_PASSWORD"
fi
exec "$db/bin/neo4j" "$1"
