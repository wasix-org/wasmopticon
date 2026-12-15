# Stage 4 repros (AI-written)

Each repro: a fresh long-run node, one router, one Artillery plateau series.

    export EDGE_BIN=$N/dev/edge-local/target/release/edge EDGE_PORT_BASE=11000 \
      EDGE_STATE=$N/edge-state-lr EDGE_LOGS=$N/evidence/edge-suite/longrun/node EDGE_MEMORY_MAX=4G EDGE_CPUS=0-3
    edge/node.sh restart
    EDGE_NODEAPI_ENDPOINT=http://127.0.0.1:11051 EDGE_NODEAPI_TOKEN=x EDGE_NODEAPI_SERVER=127.0.0.1 \
      $EDGE_BIN api confdb entity-upsert edge/longrun/repro/lr-<app>.yaml
    curl -H 'Host: lr-<app>.edge.localhost' http://127.0.0.1:11080/      # readiness
    perf/node_modules/.bin/artillery run --platform local --target http://127.0.0.1:11080 \
      --overrides '{"config":{"phases":[{"duration":30,"arrivalRate":RATE,"maxVusers":400}],"http":{"defaults":{"headers":{"Host":"lr-<app>.edge.localhost","Accept-Encoding":"identity"}}}}}' \
      perf/<scenario>.yml
    # Watch the node: cat /sys/fs/cgroup/system.slice/wasmopticon-edge-11000.service/memory.current

Or, with the same steps scripted: `edge/longrun/load.py --apps <app> --modes direct proxy v2 --rates R1 R2 --no-lock --out DIR`
(it restarts the node first).

| Bug | app / scenario | Rates | Expect |
| --- | --- | --- | --- |
| B1 jemalloc OOM | fastapi-sql / fastapi-sqlalchemy.yml | 20 then 40 | anon ~0.7 GB at 20/s; at 40/s >4 GB within ~35 s, memcg OOM kill (journalctl -k) |
| B3 fastify p95 | fastify / fastify-edgejs.yml | 80 then 160 | Edge p95 ~4 ms at 80, ~90 ms at 160; v2 6 ms at 160 |
| B4 laravel 404 | laravel / laravel-starter.yml | 40 | 404s on /suite/entry once a 2nd instance spawns (instance-local /tmp/starter.sqlite) |
