# Email Service

LeagueLedger sends e-mail through any SMTP server, using Python's `smtplib`
(`app/utils/mail.py`). There is no provider-specific API: point it at your
mail provider's SMTP relay, your own mail server, or Mailpit for local testing.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `MAIL_SERVER` | `smtp.example.com` | SMTP host |
| `MAIL_PORT` | `587` | SMTP port |
| `MAIL_STARTTLS` | `True` | Upgrade a plain connection with STARTTLS |
| `MAIL_SSL_TLS` | `False` | Use implicit TLS from the start (port 465); then `MAIL_STARTTLS` is ignored |
| `MAIL_USERNAME` | – | SMTP login. Only used when both username and password are set. |
| `MAIL_PASSWORD` | – | |
| `MAIL_FROM` | `noreply@leagueledger.net` | Sender address |
| `MAIL_FROM_NAME` | `LeagueLedger` | Sender name, `From: <name> <address>` |
| `MAIL_TIMEOUT` | `20` | Seconds to wait for the mail server, for the connection and for every reply. A server that does not answer in time counts as a failed send (logged as `SMTP error`). |
| `LEAGUELEDGER_BASE_URL` | see [Configuration](../getting-started/configuration.md) | Base of every link in a mail (verification, reset, team requests, invitations). |

The values are read once at start-up; restart the app after changing them.
`MAIL_STARTTLS` and `MAIL_SSL_TLS` are only true when they read `true` (any
case). There are no `MAIL_TLS`, `MAIL_SSL`, `MAIL_USE_CREDENTIALS` or
`MAIL_VALIDATE_CERTS` settings; such variables are ignored.

Typical settings:

=== "Port 587 (STARTTLS)"
    ```bash
    MAIL_SERVER=smtp.your-provider.example
    MAIL_PORT=587
    MAIL_STARTTLS=True
    MAIL_SSL_TLS=False
    MAIL_USERNAME=...
    MAIL_PASSWORD=...
    MAIL_FROM=noreply@your-domain.example
    ```

=== "Port 465 (implicit TLS)"
    ```bash
    MAIL_SERVER=smtp.your-provider.example
    MAIL_PORT=465
    MAIL_SSL_TLS=True
    MAIL_USERNAME=...
    MAIL_PASSWORD=...
    ```

=== "Mailpit (local)"
    ```bash
    MAIL_SERVER=mailpit
    MAIL_PORT=1025
    MAIL_STARTTLS=False
    MAIL_SSL_TLS=False
    ```

Use a sender address on a domain whose SPF and DKIM records allow your SMTP
server, otherwise verification mails tend to land in spam.

## What LeagueLedger sends

| Mail | When | Template (`app/templates/email/`) |
|---|---|---|
| Verify your e-mail address | After registration, and on "resend" (link valid 24 h) | `email_verification.html` |
| Welcome | After the address was verified | `welcome.html` |
| Password reset | From *Forgot password* (link valid 24 h; 5 requests per IP per 15 min) | `password_reset.html` |
| Team join request | To the captain when a player asks to join, with approve/deny links | `team_join_request.html` |
| Join request answered | To the player when the captain approves or denies | `join_request_response.html` |
| Invitation | Quizmaster or publican invitation with a one-time link | `invitation.html` |
| Table booking | Confirmation with the link to manage or cancel the booking | `table_booking.html` |
| Night mail | The morning after a quiz night, only to players who opted in | `night_mail.html`, `night_mail.txt` |

Every mail is `multipart/alternative` with a plain-text part (generated from
the HTML unless the template provides one) and the HTML part. Mails are
written in the recipient's language (German or English): the account's
language setting, otherwise the language of the request that triggered it.
Subjects and header values are cleaned of line breaks, and user-supplied text
such as team names is HTML-escaped, so it cannot inject headers or links.

## How mails are delivered

- Mails triggered by a page (registration, reset, join requests, invitations,
  bookings) are queued as a background task and sent **after** the response
  has gone out. A failed delivery is written to the log
  (`SMTP error: …`) and not retried; the page still reports success.
- The **night mail** is sent by a separate job, `python -m app.night_mail`, run
  by a CronJob. It sends synchronously, records every delivery so a mail is
  never sent twice, and adds `List-Unsubscribe` headers for one-click
  unsubscribe. Setup, schedule and opt-in rules: [Night Mail](../deployment/night-mail.md).

## Testing with Mailpit

The development stack in `docker-compose.yml` includes
[Mailpit](https://mailpit.axllent.org/), a fake SMTP server that catches every
mail instead of delivering it. The `app` service is already configured to use
it (`MAIL_SERVER=mailpit`, port 1025, no TLS, no login).

1. Start the stack: `docker compose up -d`.
2. Open the Mailpit web interface on port **8025** of the Docker host.
3. Trigger a mail, e.g. register a new account. The verification mail appears
   in Mailpit, where you can view the HTML and text versions and all headers,
   and click the links.

Mailpit keeps mails in memory; they are gone after a container restart.

To test the night mail without sending anything, run the job with
`--dry-run`; it only counts the mails that are due:

```bash
docker compose exec app python -m app.night_mail --dry-run
```

## Troubleshooting

1. Check that all containers are running: `docker compose ps`.
2. Look for `SMTP error` or `Failed to …` lines in the app log:
   `docker compose logs app`.
3. Verify the variables the app container actually received:
   `docker compose exec app env | grep MAIL_`.
4. Authentication errors: both `MAIL_USERNAME` and `MAIL_PASSWORD` must be set;
   with only one of them, no login is attempted.
5. TLS errors: use either STARTTLS on 587 or `MAIL_SSL_TLS=True` on 465, never
   both on the same port.
6. Links in mails point to the wrong host: set `LEAGUELEDGER_BASE_URL`.
