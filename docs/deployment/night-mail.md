# Mail after the quiz night (CronJob)

The morning after a published quiz night, players who opted in get one mail
with their team's place and quiz points, the league points, the season table
(top 5 plus their own team), the next planned night and links to the night
and league pages (issue #229). The app itself runs no background scheduler:
a Kubernetes CronJob runs `python -m app.night_mail` from the normal app image.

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

A night becomes due at **09:00 Europe/Berlin on the day after** it took
place. A night published later than that is mailed on the next job run.
Nights older than `NIGHT_MAIL_MAX_AGE_DAYS` (default 7) are never mailed, so
switching the job on does not mail the whole history.

## Exactly once

Before a mail is sent, a row in `night_mail_deliveries` (unique per user and
night) is claimed. A second run, a retry or a parallel job finds the row and
skips the mail. If the job dies between claim and send, that one mail is not
repeated (at most once). SMTP errors mark the row `failed`; later runs retry
it up to 3 times.

## Unsubscribe

Every mail has a link `/mail/unsubscribe?token=...` (HMAC-signed with
`SECRET_KEY`, bound to the purpose `night-mail-unsubscribe:v1`, no login).
Opening the link shows a confirmation button, so link scanners in mail
filters cannot unsubscribe anybody. Mail clients that support RFC 8058 use the
`List-Unsubscribe` / `List-Unsubscribe-Post: List-Unsubscribe=One-Click`
headers and unsubscribe with a single click (server-side POST).

## Environment

The job needs the same environment as the web deployment:

| Variable | Purpose |
| --- | --- |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASS` | database |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_FROM`, `MAIL_FROM_NAME`, `MAIL_STARTTLS`, `MAIL_SSL_TLS` | SMTP (same as invitation and verification mails) |
| `LEAGUELEDGER_BASE_URL` | links in the mail, e.g. `https://app.leagueledger.net` |
| `SECRET_KEY` | **must be the web app's key**, otherwise the unsubscribe links do not verify |
| `NIGHT_MAIL_SEND_HOUR` | optional, default `9` (local hour on the day after the night) |
| `NIGHT_MAIL_MAX_AGE_DAYS` | optional, default `7` |
| `TZ_LOCAL` | optional, default `Europe/Berlin` |

`python -m app.night_mail --dry-run` only logs how many mails are due.

## CronJob

Runs every 15 minutes, so a night published after 09:00 goes out shortly
after publishing. `concurrencyPolicy: Forbid` avoids overlapping runs (the
delivery log would prevent double mails anyway). Adjust names, image and the
secret/config references to the existing web deployment.

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: leagueledger-night-mail
  namespace: leagueledger-prod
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
              image: ghcr.io/christianlouis/leagueledger:latest  # same tag as the web deployment
              command: ["python", "-m", "app.night_mail"]
              envFrom:
                - secretRef:
                    name: leagueledger-env       # DB_*, MAIL_*, SECRET_KEY: same as the web pod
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
so the failed job shows up in monitoring while single bounces do not.
The web pod must have run the migrations (`0012_night_mail`) before the job
starts; the image's normal start does that.
