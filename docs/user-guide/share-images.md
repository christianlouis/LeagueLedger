# Winners Image for Social Media

Every published quiz night page (`/leaderboard/nights/<id>`) shows a winners
image next to the WhatsApp text, in two formats:

- **Post (square)**, 1080×1080: `/leaderboard/nights/<id>/share-square.png`
- **Story (portrait)**, 1080×1920: `/leaderboard/nights/<id>/share-story.png`

The labels follow the visitor's language; add `?lang=en` or `?lang=de` to fix
it, and `?download=1` to download the file instead of opening it. On devices that
support it (most phones) the **Share image** button hands the picture
straight to Instagram, WhatsApp and co.; everywhere else use **Download post
(square)** or **Download story (portrait)**.

The image shows the venue, the date, the quizmaster, the league and the top
three placements (ties included, at most five teams) with their quiz points.
It never shows players. Drafts render only for the people who may edit them.

The pub's [social media posts](publican.md#social-media-posts) page offers the
same images together with a ready-made caption, plus announcement images for
the next planned night (`/pubs/<slug>/next-square.png` and
`next-story.png`).

## Your pub's look

Publicans (and admins) set the background colour, the accent colour and the
logo on the venue page (**Quizmaster → Manage &lt;venue&gt;**,
`/quizmaster/venue`) or in the setup wizard. A PNG with a transparent
background works best; JPEG and WebP up to 5 MB are accepted, and large
logos are scaled down. Without a logo the LeagueLedger emblem is used. The
preview on the venue page shows the latest published night of the venue.

The same look is used on the league page, the pub TV page, the pub showcase,
winner cards and certificates.

## Why no AI-generated picture

The image is drawn from the real results with the Pillow imaging library.
Image models regularly misspell text, and team names and points must be
exactly right.
