# LeagueLedger Documentation

LeagueLedger runs **pub quiz leagues**. Quizmasters enter the results of each
quiz night, LeagueLedger turns the placements into league points and keeps the
league tables, and players follow their team, check in at the table and scan
codes with their phones.

The hosted instance is [app.leagueledger.net](https://app.leagueledger.net);
LeagueLedger is open source and can also be run on your own server.

## What it does

- **League tables** per season, with halfway standings, an all-time view and
  an individual **player table**.
- **Quiz night pages** with placements, round scores, a WhatsApp text and a
  winners image for social media.
- **Teams** that register themselves at the table, claim the name the
  quizmaster typed, and take in team mates by join request or winner card.
- **Check-in poster and QR codes**: players put themselves on tonight's
  player list, redeem point codes and winner cards.
- **Ranks and badges** that teams collect over all their quiz nights.
- **Season plan and calendar feed**, pub pages with table booking, and a
  full-screen **pub TV** view.
- **For phones**: installable as an app, scans saved while offline, optional
  push notifications, mail after the quiz night and team passes for Apple and
  Google Wallet.
- German and English, switchable on every page.

## Where to start

| You are … | Read |
| --- | --- |
| a **player** or team captain | [User Guide overview](user-guide/overview.md) |
| a **quizmaster** or **publican** | [Quizmaster Results](user-guide/quizmaster.md) |
| an **administrator** of a LeagueLedger site | [Admin Panel](administration/admin-panel.md) and [Roles and Permissions](administration/roles-and-permissions.md) |
| running your **own server** | [Installation](getting-started/installation.md), [Configuration](getting-started/configuration.md), [Docker Deployment](deployment/docker.md) |
| a **developer** | [Architecture](development/architecture.md) and [Contributing](contributing.md) |
| connecting **other systems** | [Public API v1](integrations/public-api.md), [Website Embed](integrations/embed-and-wordpress.md), [Social Login](integrations/social-login.md) |

## Quick links for players

- [User Accounts](user-guide/user-accounts.md): register, log in, profile, privacy
- [Teams](user-guide/teams.md): create, claim and join a team
- [QR Codes](user-guide/qr-codes.md): check-in poster, point codes, winner cards
- [Points & Achievements](user-guide/points-and-achievements.md): how the table is calculated
- [FAQ](faq.md)

## Support

1. Check the [FAQ](faq.md).
2. For anything about your league (results, teams, winner cards), ask your
   quizmaster or the pub.
3. For problems with the software, search the
   [GitHub issues](https://github.com/christianlouis/LeagueLedger/issues) and
   open a new one if your problem is not there yet.

## Contributing

Contributions to LeagueLedger and to this documentation are welcome. See the
[Contributing Guide](contributing.md).
