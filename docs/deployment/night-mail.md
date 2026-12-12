# Mail after the quiz night (CronJob)

The morning after a published quiz night, players who opted in get one mail
with their team's place and quiz points, the league points, the season table
(top 5 plus their own team), the next planned night and links to the night
and league pages (issue #229). The same job also sends the Web Push
notification "results are out" to players who switched push on (see
[Optional Features](optional-features.md#web-push-notifications)).

The web app does not send these itself: a scheduled job runs
`python -m app.night_mail` from the normal app image, for example a
Kubernetes CronJob, a host cron entry or a small loop container (see the
examples below).

## Who gets a mail

* **Opt-in only.** Users tick "Mail nach jedem Quizabend" in their profile
  (`/auth/profile#night-mail`) or on the check-in / QR success page. The
  setting is off for every existing and new account (GDPR: no mail without
  consent); the time of consent is stored in `users.night_mail_opt_in_at`
  and included in the data export.
* **Attendance, not membership.** Only users on the night's player list
  (`event_players.user_id`, from check-in, QR scan or the quizmaster's list)
  whose team has a result that night. Team members who did not play get
  nothing. This keeps the mail about "your night" and avoids mailing people
  who were not there.
* Only active accounts with a verified address.
* Only **published** nights with results. Drafts, planned and cancelled
  nights are never mailed. Nights of archived leagues are skipped.
* Language: the recipient's `users.language` (German, Du-Ton, if unset).

## When

A night becomes due at **09:00 on the day after** it took place
(`NIGHT_MAIL_SEND_HOUR`, local time in `TZ_LOCAL`, default Europe/Berlin). A night published later than that is mailed on the next job run.
Nights older than `NIGHT_MAIL_MAX_AGE_DAYS` (default 7) are never mailed, so
switching the job on does not mail the whole history.

## Exactly once

Before a mail is sent, a row in `night_mail_deliveries` (unique per user and
night) is claimed. A second run, a retry or a parallel job finds the row and
skips the mail. If the job dies between claim and send, that one mail is not
repeated (at most once). SMTP errors mark the row `failed`; later runs try
again, up to 3 attempts in total.

Data protection: at the end of every run, delivery rows older than 90 days
are deleted (they only exist to keep the job idempotent). Deleting an account
(self-service or in the admin) removes that user's delivery rows. The opt-in
stores when, where (`profile` or `offer` page) and which wording version
(`night_mail.CONSENT_VERSION`, bump it when the opt-in text changes) the user
agreed to; all of it is in the data export.

## Unsubscribe

Every mail has a link `/mail/unsubscribe?token=...` (HMAC-signed with
`SECRET_KEY`, bound to the purpose `night-mail-unsubscribe:v1`, no login).
Opening the link shows a confirmation button, so link scanners in mail
filters cannot unsubscribe anybody. Mail clients that support RFC 8058 use the
`List-Unsubscribe` / `List-Unsubscribe-Post: List-Unsubscribe=One-Click`
headers and unsubscribe with a single click (server-side POST).

**DKIM must cover the `List-Unsubscribe` and `List-Unsubscribe-Post` headers**
(RFC 8058 §4): Gmail and Yahoo only offer one-click unsubscribe when those
headers are part of a valid DKIM signature. Postmark signs them by default;
with another SMTP relay, check that it includes both headers in the DKIM
`h=` list.

The confirmation page sends `Referrer-Policy: no-referrer`, so browsers post
the confirmation with `Origin: null`. `/mail/unsubscribe` is therefore exempt
from the Origin check (`app/main.py`): it is authorised by the signed token
alone and touches no session state.

## Environment

The job needs the same environment as the web deployment:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` or `DB_DRIVER`, `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASS` | database (the primary, same as the web app) |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_FROM`, `MAIL_FROM_NAME`, `MAIL_STARTTLS`, `MAIL_SSL_TLS` | SMTP (same as invitation and verification mails) |
| `LEAGUELEDGER_BASE_URL` | links in the mail, e.g. `https://leagueledger.example.com` |
| `SECRET_KEY` | **must be the web app's key**, otherwise the unsubscribe links do not verify |
| `NIGHT_MAIL_SEND_HOUR` | optional, default `9` (local hour on the day after the night) |
| `NIGHT_MAIL_MAX_AGE_DAYS` | optional, default `7` |
| `TZ_LOCAL` | optional, default `Europe/Berlin` |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`, `PUSH_MAX_AGE_DAYS` | optional, for the "results are out" push |

`python -m app.night_mail --dry-run` only logs how many mails are due; it
sends no mail and no push.

## Scheduling

Without Kubernetes, any scheduler works as long as only one run happens at a
time. Host cron with Docker Compose:

```cron
*/15 * * * * cd /srv/leagueledger && docker compose exec -T app python -m app.night_mail
```

or the `jobs` loop service shown in [Docker Deployment](docker.md#example-production-composeyaml-with-postgresql).

### Kubernetes CronJob

Runs every 15 minutes, so a night published after 09:00 goes out shortly
after publishing. `concurrencyPolicy: Forbid` avoids overlapping runs (the
delivery log would prevent double mails anyway). Adjust names, image and the
secret/config references to the existing web deployment.

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: leagueledger-night-mail
  namespace: <namespace>
spec:
  schedule: "*/15 * * * *"
  timeZone: "Europe/Berlin"
  concurrencyPolicy: Forbid
  startingDeadlineSeconds: 600
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 3
  jobTemplate:
    spec:
      backoffLimit: 0
      activeDeadlineSeconds: 840
      template:
        spec:
          restartPolicy: Never
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
          containers:
            - name: night-mail
              image: ghcr.io/christianlouis/leagueledger:sha-<commit>  # same tag as the web deployment
              command: ["python", "-m", "app.night_mail"]
              envFrom:
                - secretRef:
                    name: leagueledger-env       # DATABASE_URL, MAIL_*, SECRET_KEY: same as the web pod
                - configMapRef:
                    name: leagueledger-config    # LEAGUELEDGER_BASE_URL etc.
              resources:
                requests:
                  cpu: 50m
                  memory: 128Mi
                limits:
                  memory: 256Mi
```

The job exits non-zero only when every mail of a run failed (e.g. SMTP down),
so the failed job shows up in monitoring while single bounces do not. Push
errors never fail the job. The last log line summarises the run:
`Night mail: <n> nights, <n> sent, <n> failed, <n> skipped, <n> old deliveries pruned`.
The web pod must have run the migrations (`0013_night_mail`) before the job
starts; the image's normal start does that.
