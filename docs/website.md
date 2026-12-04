# geraintwaters.com

Repo: `GeraintW/geraintwaters.com`. Static HTML, GitHub Pages, custom domain via `CNAME`, no build step. Live.

## Structure
- `index.html` home page: what I work on, background, writing, contact (email and LinkedIn).
- `style.css` shared styles. Warm off-white background, serif body, teal accent.
- `writing/index.html` post list, newest first. TrustAI write-up shown as "Coming soon".
- `templates/post.html` copy to `writing/<slug>/index.html`, fill in, remove the `noindex` line and TEMPLATE comment, then add an entry to `writing/index.html`.

## Decisions
- One site only, keep the geraintwaters.com domain, first person tone.
- Purpose: a professional home for content that I boost on LinkedIn. Each post has its own URL and share tags.
- Keep Provar and Mint board roles disclosed in the background section.
- No "open to work" line for now.

## To do
- Banner image for link previews.
- "Advising on AI adoption" section on the home page.
- First posts (see `content-plan.md`).
- A "Building" section once there is something to link to.
