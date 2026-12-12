# Roles and Permissions

LeagueLedger has no global "manager" role. Rights are always tied to a
**league**, a **venue inside a league** or a **pub**, and every check compares
the ids of the request (path, query string *and* form fields) with those
rights. Someone with rights in league A gets a refusal for every object of
league B, and B's data stays unchanged.

The checks live in a few helpers, which every view uses:

| Helper | File | Question it answers |
| --- | --- | --- |
| `require_admin`, `get_admin_user` | `app/auth/permissions.py` | Is the user an admin? (admin area, QR codes) |
| `quizmaster_scopes`, `can_enter_results` | `app/quiz_results.py` | For which league/venue may the user enter results and plan nights? |
| `can_edit_event` | `app/quiz_results.py` | May the user correct this night? |
| `can_merge_teams` | `app/quiz_results.py` | May the user merge teams of this league? |
| `is_publican`, `publican_grants` | `app/quiz_results.py` | Does the user own this venue (venue or pub publican)? |
| `can_edit_showcase`, `can_post_for_pub` | `app/showcase.py` | Pub page, news, bookings; social kit |
| `can_invite`, `can_manage` | `app/invitations.py` | Who may invite, resend and revoke |
| `can_export_league`, `can_export_night` | `app/csv_export.py` | CSV exports |
| `can_print_winner_cards`, `can_manage_winner_cards` | `app/winner_cards.py` | Winner cards |
| `can_download_certificates` | `app/certificates.py` | Certificates (same rule as the league CSV) |
| `can_manage_keys`, `can_revoke` | `app/api_keys.py` | API keys |
| `can_setup_pub`, `can_create_league`, `can_create_season` | `app/pub_setup.py` | Setup wizard |

Venue names are compared case- and whitespace-insensitively
(`normalize_venue`), always together with the league: a venue called
"Irish Rover" in league A has nothing to do with "Irish Rover" in league B.
Rights in an **archived** league no longer count.

## The roles

| Role | Stored in | Scope |
| --- | --- | --- |
| **Admin** | `users.is_admin` | Everything. |
| **Quizmaster** (venue) | `league_quizmasters` with `venue` | One venue of one league. |
| **Quizmaster** (league-wide) | `league_quizmasters` without `venue` | Every venue of one league. Only admins grant this. |
| **Venue publican** | `venue_publicans` | One venue of one league; owns that venue. |
| **Pub publican** | `pub_publicans` | One pub: publican rights for the pub's nights in every league the pub runs (`leagues.pub_id`). |
| **Team captain / team admin** | `team_membership.is_captain` / `is_admin`, `teams.owner_id` | Their own team only. |
| **Team member** | `team_membership` | Their own team only. |
| **Signed-in user** | – | Own profile, own teams, check-in, redeeming codes. |
| **Visitor** | – | Public pages only. |

A quizmaster grant has two extra switches, set by the admin or the venue's
publican: **may correct every night** of the venue (`can_edit_all_nights`)
and **may merge teams** (`can_merge_teams`).

A **deactivated** account (`users.is_active = false`, set by an admin or by
deleting one's own account) loses every right at once, also in sessions that
are still open on other devices: the session is cleared on the next request.

## Permission matrix

✓ = allowed, – = refused. "Own" means the league, venue or pub the role was
granted for; everything else is refused (redirect to the quizmaster start
page, `403` or `404`; visitors are sent to the login).

| Action | Route | Admin | QM (venue) | QM (league) | Venue publican | Pub publican | Captain | Member / user | Visitor |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Enter results | `POST /quizmaster/results/new` | ✓ | own venue | own league | own venue | own pub | – | – | – |
| Correct a night | `/quizmaster/events/{id}/edit` | ✓ | own nights¹ | own nights¹ | own venue | own pub | – | – | – |
| Winner cards: print, reset | `/quizmaster/events/{id}/winner-cards…` | ✓ | own venue | own league | own venue | own pub | – | – | – |
| Merge teams | `/quizmaster/teams…` | ✓ | with right² | with right² | own league | own pub's leagues | – | – | – |
| Plan nights, move, cancel | `/quizmaster/schedule…` | ✓ | own venue | own league | own venue | own pub | – | – | – |
| Rename a venue | `POST /quizmaster/schedule/rename-venue` | ✓ | – | own league | – | – | – | – | – |
| Venue page: quizmasters, rights | `/quizmaster/venue…` | ✓ | – | – | own venue | own pub | – | – | – |
| Share image look (brand) | `POST /quizmaster/venue/brand` | ✓ | – | – | own venue | own pub | – | – | – |
| Invite quizmaster for a venue | `POST /invitations` | ✓ | – | – | own venue | own pub | – | – | – |
| Invite league-wide QM, publicans | `POST /invitations` | ✓ | – | – | – | – | – | – | – |
| Resend / revoke invitation | `/invitations/{id}/…` | ✓ | – | – | own venue³ | own pub³ | – | – | – |
| Pub page and news | `/quizmaster/pubs/{id}/edit`, `/news` | ✓ | – | – | own pub⁴ | own pub | – | – | – |
| Social kit | `/quizmaster/pubs/{id}/social` | ✓ | own pub⁴ | own pub⁴ | own pub⁴ | own pub | – | – | – |
| Bookings: list | `/quizmaster/pubs/{id}/bookings` | ✓ | own pub⁴ | own pub⁴ | own pub⁴ | own pub | – | – | – |
| Bookings: settings, cancel a table | `POST …/bookings`, `…/cancel` | ✓ | – | – | own pub⁴⁷ | own pub⁷ | – | – | – |
| Bookings: paid out, refunded, pub share | `…/paid-out`, `…/refunded` | ✓ | – | – | – | – | – | – | – |
| Pub webhooks | `/quizmaster/pubs/{id}/webhooks…` | ✓ | – | – | own pub⁴ | own pub | – | – | – |
| Custom domain of a pub | `POST /quizmaster/pubs/{id}/edit` | ✓ | – | – | – | – | – | – | – |
| Setup wizard | `/quizmaster/setup…` | ✓ (also create pubs, add publicans) | – | – | – | own active pub⁸ | – | – | – |
| CSV: one night | `/leaderboard/nights/{id}/export.csv` | ✓ | own venue | own league | own venue | own pub | – | – | – |
| CSV: season table, players | `/leagues/{slug}/export/…` | ✓ | own league | own league | own league | own pub's leagues | – | – | – |
| Certificates | `/quizmaster/certificates…` | ✓ | own league | own league | own league | own pub's leagues | – | – | – |
| API keys: create | `/quizmaster/api-keys` | ✓ | own league | own league | own league | own pub's leagues | – | – | – |
| API keys: list, revoke | `/quizmaster/api-keys…` | every key | own keys | own keys | own keys | own keys | – | – | – |
| Draft nights (page, image, CSV) | `/leaderboard/nights/{id}…` | ✓ | own nights¹ | own nights¹ | own venue | own pub | – | – | – |
| Check-in poster | `/checkin/poster` | ✓ | own venue | own league | own venue | own pub | – | – | – |
| QR sets and codes, PDF, admin link | `/qr/…` (except `/qr/code/…`) | ✓ | – | – | – | – | – | – | – |
| Admin area, leagues, pubs, pub groups | `/admin/…` | ✓ | – | – | – | – | – | – | – |
| Edit team | `POST /teams/{id}/edit`, `/update` | –⁵ | – | – | – | – | own team⁶ | – | – |
| Approve / deny join requests | `/teams/approve-request/…` | – | – | – | – | – | own team | – | – |
| Check in, redeem codes, join teams | `/checkin/…`, `/redeem/…`, `/teams/…/join` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | login |

¹ Nights they entered themselves; every night of their venue (or league) with
"may correct every night". Nights delivered by the result webhook are only
changed by a new delivery.
² Only with the "may merge teams" switch.
³ Only invitations they could send today: quizmasters for their own venue.
⁴ The pub's name is the venue name in the pub's own leagues: venue publicans
and quizmasters of that venue count for the pub.
⁵ Admins change teams in the generic admin area (`/admin/team/{id}`).
⁶ Team admins and the team owner only (whoever creates or claims a team is its
owner, admin and captain); approving join requests is also open to captains.
⁷ Not a table that was already paid for: only an admin releases it (it
becomes "refund due"), and only before the pub's share was paid out.
⁸ A publican creates the house league only for a pub that never had one and
is not paused, changes its points only before the first published night, and
adds a season only while none is running or upcoming. Everything else in the
wizard (colours, invitations, poster, trial night) follows the rows above.

Public and read-only for everyone: league pages and tables, published nights
and their share images, the TV page (`/leagues/{slug}/tv`, `tv.json`), the
calendar feed, the public JSON API (`/api/public/…`), embeds, pub pages and
table booking. The result webhook (`POST /api/v1/results`) needs an HMAC
signature instead of a login.

API keys (see [Public API v1](../integrations/public-api.md)): a key acts
with its creator's current rights in that one league; it stops working when
the role is taken away.

## Form fields are checked too

Ids sent in a form are checked against the user's rights, not only ids in
the path. Examples, all covered by tests:

- Results form with `league_id`/`venue` of another league or venue: refused
  (`not_allowed`), also when correcting one's own night (a night cannot be
  moved into a league or venue the user has no rights for).
- Team names on the score sheet are looked up inside the posted league only:
  a team of another league with the same name is never booked.
- Team merge with one team of another league: refused (`different_league`).
- Venue page: changing a quizmaster grant of another league through one's own
  venue: refused.
- Winner card reset with a card of another night: `404`.
- Pub news and bookings with the id of another pub's news or booking: no change.
- Check-in and redeeming with the `team_id` of another league: refused.
- Booking a table of another pub: refused.
- Invitations with another league, another pub, without a venue
  (league-wide) or for a publican role, sent by a publican: refused.

## Tests

`tests/unit/views/test_rbac_matrix.py` builds two leagues A and B with their
own pubs, gives every role rights in A only and sends every state-changing
and every non-public read route with B's ids. It asserts a refusal, that no
page shows B's data, and that the database is unchanged row by row. Positive
controls check that the same requests work in league A. Add a route to
`b_requests()` there when you add a protected route.

Not in the matrix yet: pub webhooks, API keys, certificates and the setup
wizard. Their league and pub checks are tested in their own files
(`test_pub_webhooks.py`, `test_public_api_v1.py`, `test_certificates.py`,
`test_setup_wizard.py`).
