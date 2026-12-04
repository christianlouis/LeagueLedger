# Winners image for social media

Every published quiz night page (`/leaderboard/nights/<id>`) shows a winners image
next to the WhatsApp text:

- **Post (square)**, 1080×1080: `/leaderboard/nights/<id>/share-square.png`
- **Story (portrait)**, 1080×1920: `/leaderboard/nights/<id>/share-story.png`

Add `?download=1` for a download, `?lang=en` for English labels. On phones the
"Share image" button hands the picture straight to Instagram, WhatsApp and co.

The image shows the venue, the date, the quizmaster, the league and the top three
placements (ties included, at most five teams) with their quiz points. It never
shows players. Drafts only render for the people who may edit them.

## Your pub's look

Publicans (and admins) set the background colour, accent colour and logo on
**Quizmaster → Venue** (`/quizmaster/venue`). A PNG with a transparent background
works best; opaque logos get rounded corners. Without a logo the LeagueLedger
emblem is used. The preview shows the latest night of the venue.

## Why no AI-generated picture

The image is drawn with Pillow from the real results. Image models such as GPT
Image regularly misspell text, and team names and points must be exactly right.
An AI-generated background behind the text could be added later as an option.
