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

- `GSLIDES_TEMPLATE_ID`: approved 2026 Google Slides template ID. It must contain
  `{{attendee-name}}`, `{{certificate-text}}`, and `{{issue-date}}`.
- `STATS_SHEETS_ID`: contributor spreadsheet ID. The existing
  `Certificate generation!A2:D200` range is retained: name, email, role,
  optional fourth column. Extend the range if the approved list exceeds it.
- `CONFERENCE_DATES`: exact approved 2026 conference date text.
- `ISSUE_DATE`: approved certificate issue date text.
- `GDRIVE_CERTIFICATES_FOLDER`: optional destination folder ID for copied slides.

For Pretix attendance certificates, also set `PRETIX_API_TOKEN`,
`PRETIX_ORGANIZER`, `PRETIX_EVENT`, `ITEM_ID_GENERAL_TICKET`,
`ITEM_ID_SPEAKER_TICKET`, and `ITEM_ID_SPONSOR_TICKET` to the 2026 values.
No 2024 event or ticket IDs are reused. The original confirmed-payment and
non-test-order filtering is retained.

## Generate and review

`python util.py` uses the contributor Sheets workflow. Repeated rows with the
same email (case insensitive) produce one certificate with the combined roles
in first-seen order. A row can already contain combined role text. Conflicting
names or incomplete rows stop processing for review. Review the approved sheet
for duplicate people using different emails before generating.

The original `generate_certificates()` method remains available for Pretix.
Neither workflow sends email by default. The original Gmail delivery method is
retained behind an explicit `SEND_CERTIFICATE_EMAILS=yes` setting for a separately
authorized future delivery. Do not set it during generation or review.

PDFs are saved to local `certificates/`. Existing PDFs are skipped, as in 2024;
remove an outdated local PDF before regenerating changed text. Google Slides
copies remain in Drive. Inspect the exported PDFs against the approved design
and wording before any future delivery.

Private CSVs, PDFs, OAuth files, environment files, output directories, and the
original email delivery log are ignored by git. Keep other private inputs and
custom delivery logs outside the checkout. Do not add contributor lists to a PR.

## Still needed

The approved Slides and Sheets IDs, exact conference and issue dates, Google
OAuth credentials, and all 2026 Pretix configuration have not been supplied.
Live generation and delivery have not been run. The certificate body currently
recognizes the combined contributor roles and conference dates; compare it to
the approved wording when the template is available.
