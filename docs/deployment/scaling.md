# Scaling

LeagueLedger is a single FastAPI application. It scales horizontally: run two
or more identical containers behind a load balancer, all on one shared
database. There is no cache server or message queue to operate; the database
is the only shared state besides the upload folder.

This page lists what has to be shared, what is per process, and what to
watch. The database side (PostgreSQL, the move from MySQL) is in
[PostgreSQL & Replicas](postgresql.md).

## What must be shared

| What | Why | How |
| --- | --- | --- |
| **Database** | All data, including pictures of pubs and venues, API keys, MCP tokens, webhook and mail delivery logs | One PostgreSQL (recommended) or MySQL 8 database; every replica and job uses the primary |
| **`SECRET_KEY`** | Signs the session cookie and the unsubscribe links | Same value in every replica and every cron job |
| **Upload folder** | Profile pictures are files in `app/static/uploads/profile_pictures/`, served from local disk | One `ReadWriteMany` volume mounted at `/app/app/static/uploads` in every replica (writable for UID 10001) |
| **Configuration** | Base URL, mail, OAuth, feature switches | Same environment for all replicas |

Without a shared upload volume, a new profile picture exists only on the
replica that received the upload and is missing on the others. OAuth avatars
(external URLs) are not affected.

## What needs nothing extra

* **Sessions** are signed cookies (Starlette `SessionMiddleware`). There is no
  server-side session store, so no sticky sessions are needed.
* **Migrations** run in every container before the app starts and are
  serialised by a database lock: the first container migrates, the others
  wait and find the database up to date. The startup data steps (settings row,
  first admin) use the same lock with a shorter wait and are skipped by a
  container that does not get it in time; they are idempotent.
* **MCP** answers with stateless JSON over Streamable HTTP and keeps its OAuth
  data in the database, so any replica can serve any request.
* **Background loops** run in every replica, and are written for that:
  booking housekeeping uses conditional `UPDATE`s, outbound webhook
  deliveries are claimed before they are sent, and wallet pass updates swap a
  content hash with compare-and-set, so only one replica sends each push.

## Scheduled jobs are singletons

The night mail (`python -m app.night_mail`) and the audit-log prune
(`python -m app.admin_audit prune`) are **not** run by the web replicas. Run
each as exactly one scheduled job, e.g. a Kubernetes `CronJob` with
`concurrencyPolicy: Forbid`, independent of the number of web replicas. The
night mail claims a delivery row before each mail, so an accidental parallel
run would still not send a mail twice. See [Night Mail](night-mail.md).

## Per-process state

Some things are kept in memory of each process. With *n* replicas (and *w*
uvicorn workers each) they behave as follows:

* **Rate limits** (login, password reset mails, check-in, QR redemption,
  bookings, invitations, score sheet scans, wallet, API v1, MCP) are counted
  per process. A client whose requests are spread over all processes gets up
  to *n × w* times the limit. This is accepted: the limits are brakes against
  abuse, not quotas. The [Public API](../integrations/public-api.md) states
  the same for its limits.
* **Custom domain lookup** (`CUSTOM_DOMAINS_ENABLED`) is cached for 60 seconds
  per process; a changed pub domain is picked up by all processes within a
  minute.
* **Translations and static file hashes** are read once per process, which
  is why a deploy (new containers) is needed to change them.

## Workers per container

`WEB_CONCURRENCY` sets the number of uvicorn worker processes in a container
(default 1). Each worker is a full copy of the app, including its own rate
limit counters, background loops and database pool. Prefer more replicas with
one worker each: they are spread across nodes, probed individually and
replaced individually.

## Database connections

Each process has its own SQLAlchemy pool (default: 5 connections, up to 10
more under load, checked with `pool_pre_ping`). Plan the database's
`max_connections` for

```
replicas × workers × 15  +  cron jobs  +  migration / admin sessions
```

and leave room for rolling updates, when old and new pods run side by side.
Do not put a transaction-mode pooler (PgBouncer) in front: the migration lock
is a session-level advisory lock.

## Rolling updates and availability

* Use `/healthz` as readiness probe: a new pod gets traffic only after its
  migrations are done and the database answers; old pods keep serving
  meanwhile. Use `/livez` for liveness.
* Revisions are additive, so the old version keeps working on the upgraded
  schema during the rollout.
* Spread replicas across nodes (topology spread constraint or pod
  anti-affinity) and add a PodDisruptionBudget with `minAvailable: 1`.
* The database is the single point of failure; a replicated PostgreSQL with
  automatic failover removes it. See [PostgreSQL & Replicas](postgresql.md)
  and [Backup & Recovery](backup-recovery.md).

## Checklist for more than one replica

- [ ] PostgreSQL (or MySQL 8) reachable from all replicas, sized for the connections above
- [ ] Same `SECRET_KEY` and environment everywhere
- [ ] `ReadWriteMany` volume at `/app/app/static/uploads`
- [ ] Readiness probe on `/healthz`, liveness on `/livez`
- [ ] Night-mail and prune jobs scheduled once, not per replica
- [ ] `FORWARDED_ALLOW_IPS` matches the load balancer, so rate limits see real client IPs

See also [Production Setup](production.md) and [Docker Deployment](docker.md).
