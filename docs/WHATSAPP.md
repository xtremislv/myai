# TW-ai on WhatsApp

The same assistant on WhatsApp, through Meta's official WhatsApp Cloud API (not an unofficial WhatsApp Web library,
which breaks WhatsApp's terms and gets numbers banned). Code: `app/whatsapp/` and `app/api/routes_whatsapp.py`.

## What people get

- **Linking (the allowlist):** in TW-ai, Settings > WhatsApp: enter your number, get a code, send `LINK <code>` to the
  bot from that number (a button opens WhatsApp with the message typed in). WhatsApp vouches for the sender's number,
  so only the number's owner can link it. Unlinked numbers get one "not linked" reply every 6 hours and nothing else.
- **Chat:** the same triage as the app. Work goes to the person's departments through the Request Manager (tools,
  quotas, approvals, audit). Private questions use web research, product search, YouTube, weather, reminders, data
  analysis and dashboards. One conversation per person; `/reset` starts a new one. Commands: `/help`, `/reset`,
  `/page`, `/mute`, `/unmute`.
- **Messages in line (owner, 2026-12-29):** a message sent while another is being answered waits and is answered next, in
  order (up to 10; `app/whatsapp/lanes.py`). Codes, commands and approvals don't wait. When an answer ends in a question
  (Pay, work or private, a code, a card form, a screenshot), the messages written before it stay on hold until the person answers or
  sends anything else, so they can't cancel a payment or pass for the answer. `/reset` drops them.
- **Work or private? (owner, 2026-12-29):** a message sorted as work gets **Send as work** / **Keep private** buttons (or
  reply "work" / "private") before anything leaves the conversation (`app/sortask.py`, `bot._ask_sort`). Pictures sent
  with it wait in the gateway's memory for an hour.
- **Reels for a scout (owner, 2026-12-29):** `scout <Instagram reel link> <product or caption>` adds the reel to a find of the
  department's Shorts scout, or looks the product up and judges it (`app/whatsapp/scouts.py`). Members who may change
  the scout only; for anyone else it is an ordinary message. The word "scout" is the go-ahead, so no work-or-private
  question. Instagram itself is never opened.
- **Long answers:** WhatsApp messages stop at 4,096 characters. Answers over 3,000 characters, tables and dashboards
  go to the person's **result page**: one secret link per person (`https://tw-ai.in/r/<token>`), its content replaced
  by each new result, kept 7 days. WhatsApp gets the opening of the answer plus the link. Anyone with the link can
  open it (owner's choice): Settings has "New page link" to replace a forwarded one.
- **Notifications:** every bell notification (reminders, alerts, finished jobs, digests, shares, budget/credit
  alerts) also goes to a linked number, unless the person turns it off (Settings or `/mute`).
- **Voice notes:** transcribed on this server by the same Whisper as the app's mic button (up to ~3 minutes,
  20 a minute per person) and answered like typed text; the reply starts with what was heard.
- **Documents:** PDF, Word, Excel and text files (up to 20 MB): their text is screened like an app upload and kept
  with the WhatsApp conversation for 3 days (encrypted, as the conversation), read with each private message.
  A caption is answered at once; without one the bot says it has the file. `/reset` drops them.
- **Photos and videos (2026-11-18):** a photo (up to 5 MB) or a video (up to 16 MB, e.g. a reel saved from Instagram)
  is shown to the model as pictures: a video as up to 16 frames spread over it, plus its spoken words (Whisper, first
  3 minutes). The caption is the question; without one the bot lists the products or gadgets it shows and where to buy
  them. Nothing is stored: the pictures go to the model for that turn only (`context.attachment_images`), so a
  follow-up works from the answer. ffmpeg runs as `nobody` with limits and only the `file` protocol
  (`app/whatsapp/media.py`). Instagram links themselves give only the caption and some comments.
- **Browser in the background (2026-11-18):** the agent can use a real browser on WhatsApp (open, read, click, type,
  scroll) in a session of its own (scope `whatsapp`: no saved logins, nothing kept). There is no live view: with
  `show_person` it sends a screenshot of the page with a question and up to 3 reply buttons (a CAPTCHA or sign-in
  page, a seat map, a product to confirm), at most 3 a turn; a button's words are the person's next message.
  Booking and paying (`browser_commit`) stay in the app: the agent gets to the final choice and gives the link.
- **One-time codes (owner, 2026-12-23):** when a page asks for an OTP, the agent calls `ask_person_for_code` on the
  code field and the bot asks "reply with just the code" (`app/whatsapp/codes.py`). The person's next message is
  checked before anything else reads it: a code ("482193", "482 193", "otp is 482193", "AB12CD") is typed straight
  into that field on the same site (`Browser.fill_value` with `secret`, which also types across a row of one-digit
  boxes and marks them so snapshots show only "(filled)"), and the agent hears only that it was entered. The code is
  never added to the conversation, the history or a log. Anything else cancels the prompt and goes to the agent. The
  prompt lasts 5 minutes; a code sent up to 30 minutes after a prompt is held back ("expired, ask again") rather than
  passed on. The code still travels through WhatsApp and Meta like any message, and stays in the person's own chat.
  Not covered: a code read out in a voice note goes to the model as words. Passwords: next point.
- **Passwords (owner, 2026-12-29):** when a site needs a sign-in, the agent calls `ask_person_for_login` with the fields'
  refs and the bot sends a link to the secure login form (`/ui/#login=<token>`, 10 minutes, the person signs in to
  TW-ai). They pick a saved login of that site or type one, and may save it: personal to their saved details (their own
  key, so each use needs the link), work to the department's logins (`app/deptlogins.py`: added in Settings or in the
  form, for members only, key in the vault). A department's only login for a site is typed in with no link; asked for
  again within 15 minutes (it probably failed) the person gets the form, so a wrong password isn't tried on and on. An
  inbox task always asks. Typed on the login's own https site only (`app/loginform.py`, `Browser.fill_card`); the
  password never reaches WhatsApp, the model, the conversation or a log. Only then may the agent press that form's Sign in,
  Log in, Continue, Next or Submit button without approval (`Browser._sends_login`). Google refuses sign-ins from automated browsers.
- **Paying (owner, 2026-12-23), personal purchases:**
  - *Card:* the agent calls `ask_person_for_card` with the payment form's field refs; the bot sends a link to TW-ai's
    secure card form (`/ui/#card=<token>`, 10 minutes, the person signs in). Card numbers never go through WhatsApp
    (Meta's policy forbids asking for them in a chat). The person picks a saved card or types one and may save it to
    their own saved details; the CVV is asked every time and never stored. The server types it into the page
    (`app/cardform.py`, `Browser.fill_card`) and the agent carries on, told only that it was entered.
  - *UPI:* the agent chooses UPI / QR on the page and `show_payment_qr` sends the QR code as a picture; the person pays
    from their own UPI app (scan, or upload from the gallery) with their PIN.
  - *Pay:* `browser_commit` works in private WhatsApp chats: the run stops, the bot sends a screenshot and the order
    summary with **Pay** / **Cancel** buttons, and only that tap clicks the button (once, for that exact step, 15
    minutes). A 3-D Secure OTP afterwards goes through `ask_person_for_code`.
  - Work purchases go to Accounts, who pay with the company's cards (`app/companycards.py`); each payment is approved by Accounts.
- **Blocked sites:** tool results say what kind of block it was (address, CAPTCHA, sign-in, busy) and the agent tries
  other sources first (District and PVR INOX for movies when BookMyShow blocks this server's address).
- **Approvals:** linked admins get approval requests with Approve / Reject buttons. Someone who asked for work on
  WhatsApp gets the result there once it's approved or rejected.

## Decisions (owner, 2026-11-17)

| Question | Decision |
|---|---|
| Private data | The WhatsApp conversation is encrypted with a key derived from the server's notes key (like reminders), not the person's own key, which only their password or phone app opens. So their encrypted app chats, My files, templates and saved logins/cards are **not** reachable from WhatsApp. |
| Mail (owner, later 2026-11-17) | Mailboxes (own + their departments') can be listed, read, searched, summarized and marked from WhatsApp: mailbox logins are in the server vault. Sending mail and mail-to-sheet stay in the app (the send confirmation and My files need the person's own key). Mail text passes through Meta's servers in readable form, like every WhatsApp answer. |
| Result page | Secret link only, no sign-in. |
| Outside 24 hours | WhatsApp allows free-form messages only within 24 hours of the person's last message. Outside it, notifications go as the approved template with the title (`Reminder: Call the courier`), which Meta charges per message. |
| Confirmations | Approve / Reject buttons for admins. Live-browser steps (sign-in, OTP, CVV) and saved card/UPI filling stay in the app; those tools aren't offered on WhatsApp. |

**Privacy, knowingly:** WhatsApp Cloud API messages pass through Meta's servers in readable form (the encryption ends
at Meta), and the answers are written by Claude (Anthropic's API), as in the app.

**Meta's policy (as described to the owner, check the current text):** since 2026-01-15 Meta doesn't allow
general-purpose AI chatbots as the main service of a WhatsApp Business number. This bot is an internal tool for the
company's own staff, answering linked numbers only, which is the kind of business use still allowed. Don't open it to
the public.

## Setup in Meta (owner)

1. **A number** that is not on WhatsApp or WhatsApp Business (or delete that account first). It only needs to
   receive one SMS or call for the OTP.
2. **developers.facebook.com** > My Apps > Create App > "Connect with customers through WhatsApp". Link the
   TechWiser Business Portfolio (create it if needed).
3. **WhatsApp > API Setup** > Add phone number: display name (e.g. "TW-ai"), verify with the OTP. Copy the **Phone
   number ID** (an id, not the number).
4. **A permanent token:** business.facebook.com > Settings > Users > System users > Add (Admin) > Add assets: the
   app, full control > Generate token: the app, expiry **Never**, permissions `whatsapp_business_messaging` and
   `whatsapp_business_management`.
5. **App secret:** developers.facebook.com > the app > App settings > Basic > App secret.
6. **Notification template** (WhatsApp Manager > Message templates > Create): category **Utility**, name
   `twai_notification`, language English, body:
   `You have a new update from TW-ai: {{1}}. Reply here to see it.` (sample: `Reminder: Call the courier`).
   Wait for approval. Without it, nothing is sent outside the 24-hour window.
7. **On the server, in `/root/myai/.env`** (owner, 2026-12-18: not the Credentials page, so no one changes them
   there by mistake), then restart (`scripts/start_native.sh`):
   ```bash
   WHATSAPP_TOKEN=<permanent token>
   WHATSAPP_PHONE_ID=<phone number id>
   WHATSAPP_APP_SECRET=<app secret>
   WHATSAPP_VERIFY_TOKEN=<any long random string>
   WHATSAPP_DISPLAY_NUMBER=<bot number with country code, e.g. 9198xxxxxxxx>
   WHATSAPP_TEMPLATE=twai_notification
   WHATSAPP_TEMPLATE_LANG=en
   ```
8. **Webhook** (developers.facebook.com > the app > WhatsApp > Configuration, or Use cases > Customize >
   Configuration for an app made with "Connect with customers through WhatsApp"; Webhook > Edit): callback URL
   `https://tw-ai.in/v1/whatsapp/webhook`, verify token = `WHATSAPP_VERIFY_TOKEN` above > Verify and save. Then under
   **Webhook fields** subscribe to **messages** (easy to miss: without it nothing arrives).
9. Link your number in TW-ai (Settings > WhatsApp) and send "hi".

Until the business is verified, Meta limits how many people the number may message first each day: plenty for the team.

## Server side

- Settings: `WHATSAPP_*` in `.env` (above; `app/whatsapp/cloud.config`); `PUBLIC_APP_URL` (the result page links).
- Table `whatsapp_links` (migration 0014): number, link code (hash), 24-hour window, conversation version,
  notifications on/off, result page (encrypted) and its token hash.
- The webhook answers at once and checks Meta's signature on every call (Meta retries anything slow, which would
  run the agent again); messages run in a small pool in the gateway (`bot.EXECUTOR`, 8 at a time), one at a time per
  conversation (the rest wait in `lanes.py`, in memory only: message text never goes to Redis); Meta's retries (up to 7 days) are skipped by message id (Redis, 8 days). Each message gets a read receipt and
  "typing..." at once. A message is marked seen when queued, so a gateway restart loses the answer being
  written and the messages in line; the bot then asks the person to send them again (`bot.report_interrupted`).
- The allowlist is the linked numbers: the first thing a queued message meets, before any model call. An unlinked
  number can only send a `LINK` code or get the "not linked" reply (once per 6 hours); it never reaches the model.
- Media: Meta sends a media id; `cloud.download_media` looks up its short-lived URL with the token and downloads
  it (size checked before and during).
- Erasing a person's data unlinks their number; their WhatsApp conversation goes with their checkpoints.
- Not yet: people who use a WhatsApp username may arrive without a phone number (`from`), only a BSUID
  (`user_id`); those messages are skipped, since linking is by number. mTLS (Cloudflare ends TLS; the signature
  check covers it). Images (the agent pipeline is text only), files other than PDF/Word/Excel/text.
