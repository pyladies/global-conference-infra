# PyLadiesCon 2026 certificates

This copies Mariatta’s `certificates2024/util.py` workflow: Google Sheets or
Pretix → copy the approved Google Slides template → replace text → export PDF.
The 2024 directory is unchanged. No separate PDF renderer is introduced.

## Required configuration

Run from this directory. Install the same script dependencies: `httpx`,
`google-auth`, `google-auth-oauthlib`, and `google-api-python-client`.
Put the Google OAuth client file in local `credentials.json`; authorization
creates local `token.json`. Both are ignored by git. Reauthorize an old token
if it lacks Sheets read access.

Set these environment variables to approved values before running:

- `GSLIDES_TEMPLATE_ID`: defaults to the supplied 2026 Google Slides template
  (`13D3GAect6Ssy1jCi09LF7RMxgAuuH9bkrKXwe2kQ4-o`). It must contain
  `{{attendee-name}}`, `{{certificate-text}}`, and `{{issue-date}}`.
- `STATS_SHEETS_ID`: contributor spreadsheet ID. The existing
  `Certificate generation!A2:D` range is read to the last row: name, email,
  role, optional fourth column. Use `--range` to read other rows or another tab.
- `CONFERENCE_DATES`: exact conference date text, `5-7 December 2026`
  (used verbatim in the certificate and email text).
- `ISSUE_DATE`: defaults to `12 December 2026`, matching the approved PDF samples.
- `GDRIVE_CERTIFICATES_FOLDER`: optional destination folder ID for copied slides.

For Pretix attendance certificates, also set `PRETIX_API_TOKEN`,
`PRETIX_ORGANIZER`, `PRETIX_EVENT`, `ITEM_ID_GENERAL_TICKET`,
`ITEM_ID_SPEAKER_TICKET`, and `ITEM_ID_SPONSOR_TICKET` to the 2026 values.
No 2024 event or ticket IDs are reused. The original confirmed-payment and
non-test-order filtering is retained.

Attendee and contributor emails share one text: the thank-you line, then Recap,
Post-Conference Survey and Stay in touch sections. `RECAP_URL` and `PLAYLIST_URL` have no default
and must be set before sending; `SURVEY_URL` defaults to the 2026 survey page.
Open all three links before any delivery.

Emails are sent from `SENDER_EMAIL` (default `pyladiescon@pyladies.com`). That
address is a group, so sign in as an account that has it under Gmail
"Send mail as", or set `SENDER_EMAIL` to the signed-in address.

## Commands

    python util.py                # contributor certificates from the sheet
    python util.py contributors --range 'Organizers!A2:C40'   # only those rows
    python util.py contributors --range 'Sheet1!A2:C' --only 'Organizers!B2:B'
                                  # whole sheet read, only those people processed
    python util.py attendees      # attendee certificates from Pretix
    python util.py attendees --sample 2 --print-emails
                                  # local look: 2 per ticket type, never sends
    python util.py test ...       # one certificate, emailed to one address

`contributors` and `attendees` only generate PDFs unless `SEND_CERTIFICATE_EMAILS=yes`
is set; they print which mode they are in at the start. Add `--print-emails` to
print each email that would be sent (recipient, subject, attachment name
and text). Nothing is sent while that flag is set, even with
`SEND_CERTIFICATE_EMAILS=yes`.

Each certificate is emailed once and recorded in `email_sent_certificates.txt`.
A contributor is emailed again only when the certificate is different: a corrected
name, an added role, or another role listed on a different tab. Re-sorting the
sheet or changing a role's capitals does not send again.

## Local test

`test` generates one certificate from the real template and emails it only to
the address you give. It does not read the sheet or Pretix, does not need
`SEND_CERTIFICATE_EMAILS`, writes the PDF to `certificates_test/`, and does not
touch the sent log. Set `GDRIVE_CERTIFICATES_FOLDER` to a Drive folder of your
own to keep the Slides copy out of the conference folder.

    CONFERENCE_DATES="5-7 December 2026" python util.py test \
        --name "Your Name" --role Speaker --email you@example.com

Repeat `--role` for several roles, leave it out for an attendee certificate, and
add `--no-send` to only generate the PDF.

## Changes made
- certificate adapted to theme
- contributors with multiple roles will receive only 1 single 

## Still needed

Live generation and delivery have not been run. Remaining steps:

- Create or obtain the Google OAuth `credentials.json` (Desktop app client with
  the Drive, Slides, Sheets and Gmail APIs enabled), keep it local, and sign in
  with an account that can open the contributor sheet and the Slides template.
- Set `STATS_SHEETS_ID` (shared privately, not stored in the repo) and confirm
  the sheet has a `Certificate generation` tab with name, email and role in
  columns A to C, and a header in row 1.
- For attendee certificates, set the 2026 Pretix configuration and run
  `python util.py attendees`.
- People who are both contributors and attendees get two certificates, one from
  each run. This is accepted; nothing de-duplicates across the two sources.
- Speaker and sponsor ticket holders get the same attendee certificate as
  general admission. The ticket type is not printed; role wording comes only
  from the contributor sheet.
- Open the recap, survey and playlist links, and check the generated PDFs
  before enabling email delivery.


