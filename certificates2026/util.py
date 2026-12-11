import argparse
import httpx
import base64
import os
import os.path
import hashlib
import re

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from pathlib import Path
from email.message import EmailMessage


BASE_PRETIX_URL = "https://pretix.eu/api/v1/"
SCOPES = ["https://www.googleapis.com/auth/drive",
          "https://www.googleapis.com/auth/presentations",
"https://www.googleapis.com/auth/spreadsheets.readonly",
"https://www.googleapis.com/auth/gmail.send"
          ]
# Supply approved 2026 values through the environment; never commit credentials.
PRETIX_API_TOKEN = os.environ.get("PRETIX_API_TOKEN", "")
GSLIDES_TEMPLATE_ID = os.environ.get(
    "GSLIDES_TEMPLATE_ID", "13D3GAect6Ssy1jCi09LF7RMxgAuuH9bkrKXwe2kQ4-o"
)
GDRIVE_CERTIFICATES_FOLDER = os.environ.get("GDRIVE_CERTIFICATES_FOLDER", "")
STATS_SHEETS_ID = os.environ.get("STATS_SHEETS_ID", "")
PRETIX_ORGANIZER = os.environ.get("PRETIX_ORGANIZER", "")
PRETIX_EVENT = os.environ.get("PRETIX_EVENT", "")
CONFERENCE_DATES = os.environ.get("CONFERENCE_DATES", "")
ISSUE_DATE = os.environ.get("ISSUE_DATE", "12 December 2026")
# Links for the attendee email; only needed when SEND_CERTIFICATE_EMAILS=yes.
# No defaults for the recap and playlist: they must be set once the pages are live.
RECAP_URL = os.environ.get("RECAP_URL", "")
PLAYLIST_URL = os.environ.get("PLAYLIST_URL", "")
SURVEY_URL = os.environ.get("SURVEY_URL", "https://2026.conference.pyladies.com/survey/")
CONTRIBUTOR_SHEET_RANGE = "Certificate generation!A2:D"
# Retries for rate limits and server errors on Drive, Slides and Sheets calls.
# The Gmail send is not retried, so a lost response cannot send an email twice.
GOOGLE_API_RETRIES = 3
# Sign in as an account that has this address under Gmail "Send mail as",
# otherwise Gmail replaces it with the signed-in address.
SENDER_EMAIL = os.environ.get("SENDER_EMAIL", "pyladiescon@pyladies.com")


def required(name):
    value = globals()[name]
    if not value:
        raise ValueError(f"Set {name} to the approved 2026 value before running")
    return value


def ticket_id(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"Set {name} to the approved 2026 Pretix item ID")
    return int(value)

def attachment_filename(name, role):
    """File name recipients see on the attached PDF, as in 2025: "Name Role.pdf"."""
    return re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", f"{name} {role}").strip() + ".pdf"


def certificate_email(name, thanks):
    """Plain and HTML bodies of the certificate email, shared by attendees and contributors.

    thanks is the opening sentence, for example "Thank you for being a Speaker at PyLadiesCon."
    """
    body_plain = f"""\
Dear {name},

{thanks} Attached is your Certificate of Participation for
PyLadiesCon 2026 held from {CONFERENCE_DATES}.

* Recap

Check out our conference recap for a summary of what we've accomplished at this year's conference.

{RECAP_URL}

Watch any missed talks on our YouTube Playlist.

{PLAYLIST_URL}

* Post-Conference Survey

We would also like to invite you to share your feedback about the conference.
Please take a few minutes to fill out this form.

{SURVEY_URL}

* Stay in touch

Get news about PyLadiesCon by following us across social media platforms, and by subscribing to our YouTube channel and RSS Feed.

- Mastodon: https://fosstodon.org/@pyladiescon
- BlueSky: https://bsky.app/profile/pyladiescon.bsky.social
- Instagram: https://instagram.com/pyladiescon
- LinkedIn: https://www.linkedin.com/company/pyladiescon
- YouTube: https://www.youtube.com/@PyLadiesGlobal
- RSS Feed: https://conference.pyladies.com/index.xml

Use our hashtags: #PyLadiesCon and #PyLadies.

PyLadiesCon Organizers
"""
    body_html = f"""\
<p>Dear {name},</p>
<p>{thanks} Attached is your Certificate of Participation for
PyLadiesCon 2026 held from {CONFERENCE_DATES}.</p>
<p><b>Recap</b></p>
<p>Check out our <a href="{RECAP_URL}">conference recap</a> for a summary of what we've accomplished at this year's conference.
Watch any missed talks on our <a href="{PLAYLIST_URL}">YouTube Playlist</a>.</p>
<p><b>Post-Conference Survey</b></p>
<p>We would also like to invite you to share your feedback about the conference.
Please take a few minutes to fill out <a href="{SURVEY_URL}"><b>this form</b></a>.</p>
<p><b>Stay in touch</b></p>
<p>Get news about PyLadiesCon by following us across social media platforms like
<a href="https://fosstodon.org/@pyladiescon">Mastodon</a>,
<a href="https://bsky.app/profile/pyladiescon.bsky.social">Bluesky</a>,
<a href="https://instagram.com/pyladiescon">Instagram</a>,
<a href="https://www.linkedin.com/company/pyladiescon">LinkedIn</a>,
and by subscribing to our <a href="https://www.youtube.com/@PyLadiesGlobal">YouTube channel</a>
and <a href="https://conference.pyladies.com/index.xml">RSS Feed</a>.
Use our hashtags <b>#PyLadiesCon</b> and <b>#PyLadies</b>.</p>
<p>PyLadiesCon Organizers</p>
"""
    return body_plain, body_html


def require_email_links():
    """The recap, playlist and survey links must be set before any email is sent."""
    if os.environ.get("SEND_CERTIFICATE_EMAILS") == "yes":
        for name in ("RECAP_URL", "PLAYLIST_URL", "SURVEY_URL"):
            required(name)


def role_phrase(roles):
    """Turn ["Speaker", "MC"] into "a Speaker and an MC" for use mid-sentence.

    Roles keep the casing they have in the sheet, so names such as "Django Girls"
    survive. Each role gets its own article.
    """
    if isinstance(roles, str):
        roles = [roles]
    phrases = []
    for role in roles:
        text = role.strip()
        if not text.lower().startswith(("a ", "an ")):
            first_word = re.match(r"[A-Za-z]*", text).group()
            if 1 < len(first_word) <= 4 and first_word.isupper():
                # Short all-caps words are read letter by letter: "an MC", "a PSF".
                article = "an" if first_word[0] in "AEFHILMNORSX" else "a"
            elif re.match(r"(honou?r|honest|hour|heir)", text, re.IGNORECASE):
                article = "an"  # silent h: "an Honoured contributor"
            elif re.match(r"(uni(?!n)|use|euro|one\b)", text, re.IGNORECASE):
                article = "a"  # consonant sound: "a University liaison", "a User group lead"
            else:
                article = "an" if text[:1].lower() in "aeiou" else "a"
            text = f"{article} {text}"
        phrases.append(text)
    if len(phrases) <= 2:
        return " and ".join(phrases)
    return ", ".join(phrases[:-1]) + ", and " + phrases[-1]


class PretixWrapper:
    def __init__(self, token):
        self.headers = {"Authorization": f"Token {token}"}

    def get_orders(self):
        params = {}
        has_response = True
        url = (BASE_PRETIX_URL + f"organizers/{required('PRETIX_ORGANIZER')}/"
               f"events/{required('PRETIX_EVENT')}/orders/")
        required("PRETIX_API_TOKEN")
        index = 0
        while has_response:
            response = httpx.get(url, headers=self.headers, params=params)
            response.raise_for_status()
            url = response.json()["next"]
            has_response = url is not None
            for r in response.json()["results"]:
                index += 1
                yield r

class PyLadiesCon:
    # Local folder for exported PDFs. The test command points this somewhere else.
    output_dir = "certificates"
    # The test command sets this so it can send without SEND_CERTIFICATE_EMAILS=yes
    # and without reading or writing the sent log.
    test_mode = False
    # Set by --print-emails: print each email that would be sent, and send nothing.
    print_emails = False

    def __init__(self):
        required("GSLIDES_TEMPLATE_ID")
        required("CONFERENCE_DATES")
        required("ISSUE_DATE")
        self.pretix_wrapper = PretixWrapper(PRETIX_API_TOKEN)

        self.creds = None
        self.authorize_google()
        self.gdrive_service = build("drive", "v3", credentials=self.creds)
        self.gslides_service = build("slides", "v1", credentials=self.creds)
        self.gmail_service = build("gmail", "v1", credentials=self.creds)
        self.gsheets_service = build("sheets", "v4", credentials=self.creds)
        self.pretix_orders = 0
        self.pretix_proceeds = 0


    def authorize_google(self):
        if os.path.exists("token.json"):
            self.creds = Credentials.from_authorized_user_file("token.json", SCOPES)
        if not self.creds or not self.creds.valid:
            if self.creds and self.creds.expired and self.creds.refresh_token:
                self.creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file("credentials.json", SCOPES)
                self.creds = flow.run_local_server(port=0)
            with open("token.json", "w") as token:
                token.write(self.creds.to_json())

    def copy_presentation(self, presentation_id, attendee_name):
        body = {"name": f"PyLadiesCon 2026 Certificate: {attendee_name}"}
        if GDRIVE_CERTIFICATES_FOLDER:
            body["parents"] = [GDRIVE_CERTIFICATES_FOLDER]
        drive_response = (
            self.gdrive_service.files().copy(fileId=presentation_id, body=body).execute(num_retries=GOOGLE_API_RETRIES)
        )
        presentation_copy_id = drive_response.get("id")
        return presentation_copy_id

    def send_certificate_email(self, subject, sender_name, body_plain, body_html, sender_email, recipients, order_id, log_file=None, log_id=None, attachment_name=None):
        # Printing wins over sending, so a preview never emails anyone.
        if self.print_emails and not self.test_mode:
            print("-" * 72)
            print("NOT SENT. This is the email that would be sent:")
            print(f"From: {sender_name} <{sender_email}>")
            print(f"To: {', '.join(recipients)}")
            print(f"Subject: {subject}")
            print(f"Attachment: {attachment_name or order_id + '.pdf'}")
            print()
            print(body_plain.strip())
            print("-" * 72)
            return
        # Explicit opt-in preserves the original delivery workflow without sending by default.
        if not self.test_mode and os.environ.get("SEND_CERTIFICATE_EMAILS") != "yes":
            return
        LOG_FILE = log_file or "email_sent_certificates.txt"
        # order_id names the PDF; log_id is what marks a recipient as already emailed.
        log_id = log_id or order_id

        if not self.test_mode and Path(LOG_FILE).exists():
            with open(LOG_FILE, "r") as rf:
                # Whole-line match: "ABCDE-1" must not be found inside "ABCDE-10".
                if log_id in rf.read().splitlines():
                    print(f"WARN: {', '.join(recipients)} was already sent this certificate ({log_id}). Skipping")
                    return

        message = EmailMessage()
        message.set_content(body_plain)
        message.add_alternative(body_html, subtype="html")

        with open(f"./{self.output_dir}/{order_id}.pdf","rb") as f:
            content = f.read()
            message.add_attachment(content, maintype="application", subtype="pdf", filename=attachment_name or f"{order_id}.pdf")


        message["Subject"] = subject
        message["From"] = f"{sender_name} <{sender_email}>"
        message["To"] = ", ".join(recipients)

        encoded_message = base64.urlsafe_b64encode(message.as_bytes()).decode()
        create_message = {"raw": encoded_message}
        recipients = recipients

        send_message = (
            self.gmail_service.users()
            .messages()
            .send(userId="me", body=create_message)
            .execute()
        )

        if self.test_mode:
            return

        # Register who gets the email in case of emergency
        with open(LOG_FILE, "a") as f:
            f.write(log_id)
            f.write("\n")

    def generate_certificates(self, sample_per_ticket=None):
        """Attendee certificates from Pretix orders.

        sample_per_ticket stops after that many certificates of each ticket type,
        for a quick local look without going through every order.
        """
        if sample_per_ticket is not None:
            if sample_per_ticket < 1:
                raise ValueError("The sample size must be 1 or more")
            if os.environ.get("SEND_CERTIFICATE_EMAILS") == "yes" and not self.print_emails:
                raise ValueError("A sample run is a local look and cannot send emails: "
                                 "unset SEND_CERTIFICATE_EMAILS")
        require_email_links()
        tickets = {ticket_id(name): label for name, label in (
            ("ITEM_ID_GENERAL_TICKET", "general"), ("ITEM_ID_SPEAKER_TICKET", "speaker"),
            ("ITEM_ID_SPONSOR_TICKET", "sponsor"))}
        sampled = dict.fromkeys(tickets, 0)

        response = self.pretix_wrapper.get_orders()
        for order in response:
            if sample_per_ticket is not None and all(n >= sample_per_ticket for n in sampled.values()):
                break

            # "p" is a paid order. Cancelled, expired and pending orders get no certificate.
            if not order["testmode"] and order.get("status") == "p":
                items = order["positions"]

                payment_confirmed = False

                for payment in order["payments"]:
                    if payment["state"] == "confirmed":
                        payment_confirmed = True

                if payment_confirmed:
                    for item in items:
                        if item["item"] in tickets:
                            order_position = f"{item['order']}-{item['positionid']}"
                            if item.get("canceled"):
                                continue
                            attendee_name = (item.get("attendee_name") or "").strip()
                            attendee_email = item.get("attendee_email") or order.get("email")
                            if not attendee_name or not attendee_email:
                                print(f"WARN: {order_position} has no attendee name or email. Skipping")
                                continue
                            if sample_per_ticket is not None:
                                if sampled[item["item"]] >= sample_per_ticket:
                                    continue
                                sampled[item["item"]] += 1
                            print(f"{order_position} ({tickets[item['item']]} ticket): {attendee_name} <{attendee_email}>")
                            self.generate_certificate(order_position, attendee_name)

                            body_plain, email_template = certificate_email(
                                attendee_name, "Thank you for participating at PyLadiesCon.")
                            self.send_certificate_email(f"Certificate of Attendance and Post-Conference Survey",
                                                        "PyLadiesCon Organizers",
                                                        body_plain=body_plain,
                                                        body_html=email_template, sender_email=SENDER_EMAIL,
                                                        recipients=[attendee_email],
                                                        order_id=order_position,
                                                        attachment_name=attachment_filename(attendee_name, "Attendee"))

    def generate_certificate(self, order_id, attendee_name, attendee_role=None):
        """Export one certificate PDF. attendee_role is a role or a list of roles."""
        Path(self.output_dir).mkdir(exist_ok=True)
        filename = f"{order_id}.pdf"
        if self.test_mode or not os.path.exists(f"./{self.output_dir}/{filename}"):
            presentation_id = self.copy_presentation(GSLIDES_TEMPLATE_ID, order_id)

            if attendee_role:
                certificate_text = (
                    "In recognition of your contribution to PyLadiesCon 2026 "
                    f"as {role_phrase(attendee_role)}."
                )
            else:
                certificate_text = f"For participating in PyLadiesCon 2026, held {CONFERENCE_DATES}."
            replacements = (("attendee-name", attendee_name),
                            ("certificate-text", certificate_text),
                            ("issue-date", ISSUE_DATE))
            requests = [{"replaceAllText": {
                "containsText": {"text": "{{" + placeholder + "}}", "matchCase": True},
                "replaceText": value,
            }} for placeholder, value in replacements]
            body = {"requests": requests}
            response = self.gslides_service.presentations().batchUpdate(presentationId=presentation_id,
                                                                        body=body).execute(num_retries=GOOGLE_API_RETRIES)
            # A placeholder that is not in the template would be exported as literal text.
            missing = [
                "{{" + placeholder + "}}"
                for (placeholder, _), reply in zip(replacements, response.get("replies", []))
                if not reply.get("replaceAllText", {}).get("occurrencesChanged")
            ]
            if missing or len(response.get("replies", [])) != len(replacements):
                message = f"Template {GSLIDES_TEMPLATE_ID} is missing placeholders: {', '.join(missing) or 'unknown'}"
                try:
                    # Do not leave the half-filled copy behind in Drive.
                    self.gdrive_service.files().delete(fileId=presentation_id).execute(num_retries=GOOGLE_API_RETRIES)
                except Exception as exc:
                    message += f" (the Slides copy {presentation_id} could not be deleted: {exc})"
                raise ValueError(message)
            stream = self.gdrive_service.files().export(fileId=presentation_id, mimeType="application/pdf").execute(num_retries=GOOGLE_API_RETRIES)
            with open(f"./{self.output_dir}/{filename}", "wb") as f:
                f.write(stream)

    def generate_volunteer_speaker_certificates(self, sheet_range=None, only_range=None):
        """Certificates for the rows in sheet_range (columns: name, email, role).

        only_range limits who is processed to the email addresses found in that range.
        The whole of sheet_range is still read, checked and merged, so those people get
        exactly the certificate and email they would get in the full run.
        """
        sheet_range = sheet_range or CONTRIBUTOR_SHEET_RANGE
        required("STATS_SHEETS_ID")
        require_email_links()
        sheet = self.gsheets_service.spreadsheets()
        result = (
        sheet.values()
        .get(spreadsheetId=STATS_SHEETS_ID, range=sheet_range)
        .execute(num_retries=GOOGLE_API_RETRIES)
    )
        values = result.get("values", [])
        # Merge repeated contributor rows by email, retaining all listed roles.
        contributors = {}
        # Report problems by real sheet row, whatever row the range starts at.
        first_row = re.search(r"![A-Za-z]+(\d+)", sheet_range)
        for row_number, row in enumerate(values, start=int(first_row.group(1)) if first_row else 1):
            if not any(value.strip() for value in row):
                continue  # blank spacer row
            if len(row) < 3 or not all(value.strip() for value in row[:3]):
                raise ValueError(f"Sheet row {row_number} needs a name, email and role")
            name, email, role = (value.strip() for value in row[:3])
            if "@" not in email or "@" in name:
                raise ValueError(f"Sheet row {row_number}: expected name, email, role in that order")
            key = email.casefold()
            if key not in contributors:
                contributors[key] = {"name": name, "email": email, "roles": []}
            contributor = contributors[key]
            if contributor["name"] != name:
                raise ValueError(f"Sheet row {row_number} has a different name for an email seen earlier")
            # A cell can list several roles separated by semicolons.
            row_roles = [part.strip() for part in role.split(";") if part.strip()]
            if not row_roles:
                raise ValueError(f"Sheet row {row_number} needs a role")
            for one_role in row_roles:
                seen = {existing.casefold() for existing in contributor["roles"]}
                if one_role.casefold() not in seen:
                    contributor["roles"].append(one_role)
        if only_range is not None:
            if not only_range.strip():
                raise ValueError("--only needs a sheet range, for example 'Organizers!B2:B'")
            only_values = (
                sheet.values()
                .get(spreadsheetId=STATS_SHEETS_ID, range=only_range)
                .execute(num_retries=GOOGLE_API_RETRIES)
                .get("values", [])
            )
            only = {cell.strip().casefold() for row in only_values for cell in row if "@" in cell}
            if not only:
                raise ValueError(f"No email addresses found in {only_range}")
            for missing in sorted(only - contributors.keys()):
                print(f"WARN: {missing} is in {only_range} but not in {sheet_range}. Skipping")
            total = len(contributors)
            contributors = {key: value for key, value in contributors.items() if key in only}
            print(f"Only the {len(contributors)} of {total} people listed in {only_range}.")
        for key, contributor in contributors.items():
            name, email = contributor["name"], contributor["email"]
            roles = contributor["roles"]
            role = role_phrase(roles)
            print(f"{name} <{email}>: {role}")
            # The PDF name covers name and roles, so a corrected sheet row gets a new PDF
            # instead of silently reusing the one generated before the correction.
            # The sent log is keyed on email, name and the set of roles: re-sorting the
            # sheet or changing a role's capitals does not email anyone twice, while a
            # corrected name, an added role, or a different role on another tab does
            # send that new certificate.
            content = "|".join([key, name, *roles])
            id = "contributor-" + hashlib.sha256(content.encode()).hexdigest()[:20]
            sent_content = "|".join([key, name, *sorted({role.casefold() for role in roles})])
            sent_id = "contributor-sent-" + hashlib.sha256(sent_content.encode()).hexdigest()[:20]
            self.generate_certificate(id, name, roles)
            body_plain, email_template = certificate_email(
                name, f"Thank you for being {role} at PyLadiesCon.")
            self.send_certificate_email(f"Thank you for being {role} at PyLadiesCon",
                                        "PyLadiesCon Organizers",
                                        body_plain=body_plain,
                                        body_html=email_template, sender_email=SENDER_EMAIL,
                                        recipients=[email],
                                        order_id=id, log_id=sent_id,
                                        attachment_name=attachment_filename(name, ", ".join(roles)))


    def send_test_certificate(self, name, email, roles=None, send=True):
        """Generate one certificate from the real template and email it to one address.

        Reads nothing from the contributor sheet or Pretix, always regenerates the PDF,
        writes it to certificates_test/, and leaves the sent log alone.
        """
        self.test_mode = True
        self.output_dir = "certificates_test"
        roles = [role for role in (roles or []) if role.strip()]
        id = "test-" + hashlib.sha256("|".join([email, name, *(roles or [])]).encode()).hexdigest()[:12]
        self.generate_certificate(id, name, roles)
        print(f"Generated {self.output_dir}/{id}.pdf")
        if not send:
            return
        # Same subject and text as the real email, so the test shows what recipients get.
        if roles:
            subject = f"Thank you for being {role_phrase(roles)} at PyLadiesCon"
            thanks = f"Thank you for being {role_phrase(roles)} at PyLadiesCon."
        else:
            subject = "Certificate of Attendance and Post-Conference Survey"
            thanks = "Thank you for participating at PyLadiesCon."
        body_plain, body_html = certificate_email(name, thanks)
        note = "This is a test send. Nothing was sent to anyone else."
        self.send_certificate_email(
            f"[TEST] {subject}",
            "PyLadiesCon Organizers",
            body_plain=f"{body_plain}\n[{note}]\n",
            body_html=f"{body_html}<p><i>[{note}]</i></p>",
            sender_email=SENDER_EMAIL,
            recipients=[email],
            order_id=id,
            attachment_name=attachment_filename(name, ", ".join(roles) or "Attendee"))
        print(f"Sent the test certificate to {email}")


def main():
    parser = argparse.ArgumentParser(description="PyLadiesCon 2026 certificates")
    commands = parser.add_subparsers(dest="command")
    contributors = commands.add_parser(
        "contributors", help="certificates from the contributor sheet (the default)")
    contributors.add_argument(
        "--range", default=CONTRIBUTOR_SHEET_RANGE,
        help=f"sheet range to read, for example 'Organizers!A2:C40' in single quotes (default: {CONTRIBUTOR_SHEET_RANGE})")
    contributors.add_argument(
        "--only",
        help="process only the people whose email is in this range, for example 'Organizers!B2:B'")
    attendees = commands.add_parser("attendees", help="certificates from Pretix orders")
    attendees.add_argument(
        "--sample", type=int, metavar="N",
        help="local look only: stop after N certificates of each ticket type; refuses to send")
    for command in (contributors, attendees):
        command.add_argument(
            "--print-emails", action="store_true",
            help="print each email that would be sent, and send nothing")
    test = commands.add_parser("test", help="generate one certificate and email it to one address")
    test.add_argument("--name", required=True, help="name to print on the certificate")
    test.add_argument("--email", required=True, help="the only address the test email goes to")
    test.add_argument("--role", action="append",
                      help="contributor role, repeat for several; leave out for an attendee certificate")
    test.add_argument("--no-send", action="store_true", help="only generate the PDF")
    args = parser.parse_args()

    print_emails = getattr(args, "print_emails", False)
    sample = getattr(args, "sample", None)
    if sample is not None and sample < 1:
        parser.error("--sample needs a number of 1 or more")
    if sample is not None and os.environ.get("SEND_CERTIFICATE_EMAILS") == "yes" and not print_emails:
        parser.error("--sample is for a local look and cannot be combined with SEND_CERTIFICATE_EMAILS=yes")
    only = getattr(args, "only", None)
    if only is not None and not only.strip():
        parser.error("--only needs a sheet range, for example 'Organizers!B2:B'")
    util = PyLadiesCon()
    util.print_emails = print_emails
    if args.command == "test":
        util.send_test_certificate(args.name, args.email, args.role, send=not args.no_send)
        return
    sending = os.environ.get("SEND_CERTIFICATE_EMAILS") == "yes"
    if print_emails:
        print("Emails are printed, not sent.")
    else:
        print("Emails WILL be sent." if sending else "Emails are off: generating PDFs only.")
    if args.command == "attendees":
        util.generate_certificates(sample_per_ticket=args.sample)
    else:
        util.generate_volunteer_speaker_certificates(
            getattr(args, "range", None), getattr(args, "only", None))


if __name__ == "__main__":
    main()
