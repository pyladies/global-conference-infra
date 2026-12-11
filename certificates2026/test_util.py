"""Offline checks; no Google authorization, Pretix requests, or email delivery."""
import argparse
import ast
import contextlib
import io
import base64
from email.message import EmailMessage
import hashlib
import os
import re
from pathlib import Path
import tempfile
from textwrap import dedent
import unittest
from unittest.mock import Mock, patch


# Load the actual functions without importing optional Google client libraries.
tree = ast.parse(Path(__file__).with_name('util.py').read_text())
namespace = dict(os=os, Path=Path, argparse=argparse, hashlib=hashlib, dedent=dedent, re=re, base64=base64,
                 EmailMessage=EmailMessage, SENDER_EMAIL='sender@example.invalid',
                 CONTRIBUTOR_SHEET_RANGE='Certificate generation!A2:D',
                 GOOGLE_API_RETRIES=0,
                 RECAP_URL='', PLAYLIST_URL='', SURVEY_URL='')
exec(compile(ast.Module(body=[node for node in tree.body
    if isinstance(node, (ast.ClassDef, ast.FunctionDef))], type_ignores=[]),
    'util.py', 'exec'), namespace)
PyLadiesCon = namespace['PyLadiesCon']


class CertificateTests(unittest.TestCase):
    def setUp(self):
        self.util = PyLadiesCon.__new__(PyLadiesCon)
        namespace.update(STATS_SHEETS_ID='test-sheet', GSLIDES_TEMPLATE_ID='test-template',
                         CONFERENCE_DATES='approved dates', ISSUE_DATE='approved issue date')

    def test_combines_roles_and_case_insensitive_email(self):
        self.util.gsheets_service = Mock()
        self.util.gsheets_service.spreadsheets().values().get().execute.return_value = {
            'values': [['Example Person', 'example@example.invalid', 'Speaker'],
                       ['Example Person', 'EXAMPLE@example.invalid', 'Volunteer'],
                       ['Example Person', 'example@example.invalid', 'Speaker']]}
        self.util.generate_certificate = Mock()
        self.util.send_certificate_email = Mock()
        self.util.generate_volunteer_speaker_certificates()
        self.util.generate_certificate.assert_called_once()
        self.assertEqual(self.util.generate_certificate.call_args.args[1:],
                         ('Example Person', ['Speaker', 'Volunteer']))

    def test_rejects_conflicting_names_before_generation(self):
        self.util.gsheets_service = Mock()
        self.util.gsheets_service.spreadsheets().values().get().execute.return_value = {
            'values': [['First', 'test@example.invalid', 'Speaker'],
                       ['Second', 'test@example.invalid', 'Volunteer']]}
        self.util.generate_certificate = Mock()
        with self.assertRaises(ValueError):
            self.util.generate_volunteer_speaker_certificates()
        self.util.generate_certificate.assert_not_called()

    def test_replaces_all_three_approved_placeholders(self):
        self.util.gslides_service = Mock()
        self.util.gdrive_service = Mock()
        self.util.copy_presentation = Mock(return_value='copied-slide')
        self.util.gdrive_service.files().export().execute.return_value = b'test PDF'
        self.util.gslides_service.presentations().batchUpdate().execute.return_value = {
            'replies': [{'replaceAllText': {'occurrencesChanged': 1}}] * 3}
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            try:
                os.chdir(directory)
                self.util.generate_certificate('test', 'Example', 'panel moderator and workshop facilitator')
                self.assertEqual(Path('certificates/test.pdf').read_bytes(), b'test PDF')
            finally:
                os.chdir(previous)
        requests = self.util.gslides_service.presentations().batchUpdate.call_args.kwargs['body']['requests']
        replacements = {r['replaceAllText']['containsText']['text']:
                        r['replaceAllText']['replaceText'] for r in requests}
        self.assertEqual(set(replacements), {'{{attendee-name}}', '{{certificate-text}}', '{{issue-date}}'})
        self.assertEqual(replacements['{{certificate-text}}'],
                         'In recognition of your contribution to PyLadiesCon 2026 as a panel moderator and workshop facilitator.')
        self.assertEqual(replacements['{{issue-date}}'], 'approved issue date')

    def test_contributor_email_has_the_recap_survey_and_stay_in_touch_sections(self):
        self.util.gsheets_service = Mock()
        self.util.gsheets_service.spreadsheets().values().get().execute.return_value = {
            'values': [['Example Person', 'example@example.invalid', 'Organizer']]}
        self.util.generate_certificate = Mock()
        self.util.send_certificate_email = Mock()
        links = dict(RECAP_URL='https://recap.invalid', PLAYLIST_URL='https://playlist.invalid',
                     SURVEY_URL='https://survey.invalid')
        namespace.update(links)
        try:
            self.util.generate_volunteer_speaker_certificates()
        finally:
            namespace.update(RECAP_URL='', PLAYLIST_URL='', SURVEY_URL='')
        sent = self.util.send_certificate_email.call_args.kwargs
        self.assertEqual(sent['attachment_name'], 'Example Person Organizer.pdf')
        for body in (sent['body_plain'], sent['body_html']):
            self.assertIn('Thank you for being an Organizer at PyLadiesCon.', body)
            self.assertIn('Stay in touch', body)
            for link in links.values():
                self.assertIn(link, body)

    def test_contributor_send_needs_the_links(self):
        self.util.gsheets_service = Mock()
        self.util.send_certificate_email = Mock()
        with patch.dict(os.environ, {'SEND_CERTIFICATE_EMAILS': 'yes'}, clear=True):
            with self.assertRaisesRegex(ValueError, 'RECAP_URL'):
                self.util.generate_volunteer_speaker_certificates()
        self.util.send_certificate_email.assert_not_called()

    def test_semicolon_roles_are_split_and_only_limits_who_is_processed(self):
        self.util.gsheets_service = Mock()
        self.util.generate_certificate = Mock()
        self.util.send_certificate_email = Mock()
        self.util.gsheets_service.spreadsheets().values().get().execute.side_effect = [
            {'values': [['One', 'one@example.invalid', 'Post-production; Organiser'],
                        ['One', 'one@example.invalid', 'organiser'],
                        ['Two', 'two@example.invalid', 'Panelist']]},
            {'values': [['One', 'ONE@example.invalid', 'whatever'], ['Gone', 'gone@example.invalid']]}]
        self.util.generate_volunteer_speaker_certificates('Sheet1!A2:C', 'Organizers!A2:C')
        self.util.generate_certificate.assert_called_once()
        self.assertEqual(self.util.generate_certificate.call_args.args[1:],
                         ('One', ['Post-production', 'Organiser']))
        sent = self.util.send_certificate_email.call_args.kwargs
        self.assertEqual(sent['recipients'], ['one@example.invalid'])
        self.assertIn('Thank you for being a Post-production and an Organiser at PyLadiesCon.',
                      sent['body_plain'])

    def test_attendee_sample_stops_after_n_per_ticket_type(self):
        def order(code, item):
            return dict(testmode=False, status='p', email='buyer@example.invalid', payments=[{'state': 'confirmed'}],
                        positions=[dict(item=item, order=code, positionid=1, attendee_name='Example',
                                        attendee_email='a@example.invalid')])
        self.util.pretix_wrapper = Mock()
        self.util.pretix_wrapper.get_orders.return_value = iter(
            [order('G1', 1), order('G2', 1), order('S1', 2), order('P1', 3), order('NEVER', 1)])
        self.util.generate_certificate = Mock()
        self.util.send_certificate_email = Mock()
        ids = {'ITEM_ID_GENERAL_TICKET': '1', 'ITEM_ID_SPEAKER_TICKET': '2', 'ITEM_ID_SPONSOR_TICKET': '3'}
        with patch.dict(os.environ, ids, clear=True):
            self.util.generate_certificates(sample_per_ticket=1)
        self.assertEqual([call.args[0] for call in self.util.generate_certificate.call_args_list],
                         ['G1-1', 'S1-1', 'P1-1'])

    def test_attachment_filename(self):
        attachment_filename = namespace['attachment_filename']
        self.assertEqual(attachment_filename('Example Person', 'Speaker, Volunteer'),
                         'Example Person Speaker, Volunteer.pdf')
        self.assertEqual(attachment_filename('A/B: C', 'Attendee'), 'A-B- C Attendee.pdf')

    def test_role_phrase(self):
        role_phrase = namespace['role_phrase']
        self.assertEqual(role_phrase(['Speaker', 'Volunteer']), 'a Speaker and a Volunteer')
        self.assertEqual(role_phrase(['Volunteer at Django Girls']), 'a Volunteer at Django Girls')
        self.assertEqual(role_phrase(['MC']), 'an MC')
        self.assertEqual(role_phrase(['Honoured contributor', 'University liaison', 'Uninvited guest']),
                         'an Honoured contributor, a University liaison, and an Uninvited guest')
        self.assertEqual(role_phrase(['PyLadies organizer']), 'a PyLadies organizer')
        self.assertEqual(role_phrase(['Infrastructure Lead', 'Program Co-Lead', 'Keynote Speaker']),
                         'an Infrastructure Lead, a Program Co-Lead, and a Keynote Speaker')

    def test_missing_template_placeholder_stops_before_export(self):
        self.util.gslides_service = Mock()
        self.util.gdrive_service = Mock()
        self.util.copy_presentation = Mock(return_value='copied-slide')
        self.util.gslides_service.presentations().batchUpdate().execute.return_value = {
            'replies': [{'replaceAllText': {'occurrencesChanged': 1}}, {'replaceAllText': {}},
                        {'replaceAllText': {'occurrencesChanged': 1}}]}
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            try:
                os.chdir(directory)
                with self.assertRaisesRegex(ValueError, 'certificate-text'):
                    self.util.generate_certificate('test', 'Example', 'Speaker')
                self.util.gdrive_service.files().delete.assert_called_once_with(fileId='copied-slide')
                self.assertFalse(Path('certificates/test.pdf').exists())
            finally:
                os.chdir(previous)

    def test_blank_sheet_rows_are_skipped_and_changed_rows_get_a_new_id(self):
        self.util.gsheets_service = Mock()
        self.util.generate_certificate = Mock()
        self.util.send_certificate_email = Mock()
        get = self.util.gsheets_service.spreadsheets().values().get().execute
        get.return_value = {'values': [['Example', 'a@example.invalid', 'Speaker'], [], ['', ' ']]}
        self.util.generate_volunteer_speaker_certificates()
        first_id = self.util.generate_certificate.call_args.args[0]
        get.return_value = {'values': [['Example', 'a@example.invalid', 'Speaker'],
                                       ['Example', 'a@example.invalid', 'Volunteer']]}
        self.util.generate_certificate.reset_mock()
        self.util.generate_volunteer_speaker_certificates()
        self.assertNotEqual(first_id, self.util.generate_certificate.call_args.args[0])
        # An added role is a different certificate, so it has a different sent-log key.
        log_ids = [call.kwargs['log_id'] for call in self.util.send_certificate_email.call_args_list]
        self.assertNotEqual(log_ids[0], log_ids[1])

    def test_resorted_or_recapitalised_rows_keep_the_same_sent_log_key(self):
        self.util.gsheets_service = Mock()
        self.util.generate_certificate = Mock()
        self.util.send_certificate_email = Mock()
        get = self.util.gsheets_service.spreadsheets().values().get().execute
        for rows in ([['Example', 'a@example.invalid', 'Speaker'], ['Example', 'A@example.invalid', 'Volunteer']],
                     [['Example', 'a@example.invalid', 'volunteer'], ['Example', 'a@example.invalid', 'SPEAKER']]):
            get.return_value = {'values': rows}
            self.util.generate_volunteer_speaker_certificates()
        log_ids = [call.kwargs['log_id'] for call in self.util.send_certificate_email.call_args_list]
        self.assertEqual(log_ids[0], log_ids[1])

    def test_sent_log_uses_log_id_and_skips_the_second_send(self):
        self.util.gmail_service = Mock()
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            try:
                os.chdir(directory)
                Path('certificates').mkdir()
                Path('certificates/file-id.pdf').write_bytes(b'pdf')
                with patch.dict(os.environ, {'SEND_CERTIFICATE_EMAILS': 'yes'}):
                    for _ in range(2):
                        self.util.send_certificate_email('subject', 'sender', 'plain', '<p>html</p>',
                                                         'sender@example.invalid', ['a@example.invalid'],
                                                         'file-id', log_id='log-id')
                self.assertEqual(Path('email_sent_certificates.txt').read_text(), 'log-id\n')
            finally:
                os.chdir(previous)
        send = self.util.gmail_service.users().messages().send
        send.assert_called_once()
        # The Gmail send must never be retried.
        send.return_value.execute.assert_called_once_with()

    def test_range_is_passed_through_and_errors_name_the_real_sheet_row(self):
        self.util.gsheets_service = Mock()
        self.util.generate_certificate = Mock()
        values = self.util.gsheets_service.spreadsheets().values()
        values.get().execute.return_value = {
            'values': [['Example', 'a@example.invalid', 'Speaker'], ['b@example.invalid', 'Swapped', 'Speaker']]}
        with self.assertRaisesRegex(ValueError, 'Sheet row 11: expected name, email, role'):
            self.util.generate_volunteer_speaker_certificates('Organizers!A10:C40')
        self.assertEqual(values.get.call_args.kwargs['range'], 'Organizers!A10:C40')
        self.util.generate_certificate.assert_not_called()

    def test_test_command_sends_to_one_address_and_leaves_the_log_alone(self):
        self.util.gmail_service = Mock()
        self.util.gslides_service = Mock()
        self.util.gdrive_service = Mock()
        self.util.copy_presentation = Mock(return_value='copied-slide')
        self.util.gdrive_service.files().export().execute.return_value = b'test PDF'
        self.util.gslides_service.presentations().batchUpdate().execute.return_value = {
            'replies': [{'replaceAllText': {'occurrencesChanged': 1}}] * 3}
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            try:
                os.chdir(directory)
                Path('email_sent_certificates.txt').write_text('existing\n')
                with patch.dict(os.environ, {}, clear=True):
                    self.util.send_test_certificate('Example', 'me@example.invalid', ['Speaker', ' '])
                self.assertEqual(Path('email_sent_certificates.txt').read_text(), 'existing\n')
                self.assertEqual(len(list(Path('certificates_test').glob('*.pdf'))), 1)
                self.assertFalse(Path('certificates').exists())
            finally:
                os.chdir(previous)
        send = self.util.gmail_service.users().messages().send
        send.assert_called_once()
        raw = base64.urlsafe_b64decode(send.call_args.kwargs['body']['raw']).decode()
        self.assertIn('To: me@example.invalid', raw)
        self.assertIn('Subject: [TEST]', raw)
        self.assertIn('filename="Example Speaker.pdf"', raw)

    def test_sent_log_matches_whole_lines_only(self):
        self.util.gmail_service = Mock()
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            try:
                os.chdir(directory)
                Path('certificates').mkdir()
                Path('certificates/ABCDE-1.pdf').write_bytes(b'pdf')
                Path('email_sent_certificates.txt').write_text('ABCDE-10\n')
                with patch.dict(os.environ, {'SEND_CERTIFICATE_EMAILS': 'yes'}):
                    self.util.send_certificate_email('subject', 'sender', 'plain', '<p>html</p>',
                                                     'sender@example.invalid', ['a@example.invalid'], 'ABCDE-1')
                self.util.gmail_service.users().messages().send.assert_called_once()
                self.assertEqual(Path('email_sent_certificates.txt').read_text(), 'ABCDE-10\nABCDE-1\n')
            finally:
                os.chdir(previous)

    def test_attendees_skip_unpaid_cancelled_and_nameless_positions(self):
        position = lambda n, **extra: dict(item=1, order='ORDER', positionid=n, attendee_name='Example',
                                           attendee_email=None, **extra)
        paid = [{'state': 'confirmed'}]
        self.util.pretix_wrapper = Mock()
        self.util.pretix_wrapper.get_orders.return_value = [
            dict(testmode=False, status='c', email='x@example.invalid', payments=paid, positions=[position(1)]),
            dict(testmode=False, status='p', email='buyer@example.invalid', payments=paid,
                 positions=[position(1), position(2, canceled=True),
                            dict(position(3), attendee_name=None)])]
        self.util.generate_certificate = Mock()
        self.util.send_certificate_email = Mock()
        ids = {'ITEM_ID_GENERAL_TICKET': '1', 'ITEM_ID_SPEAKER_TICKET': '2', 'ITEM_ID_SPONSOR_TICKET': '3'}
        with patch.dict(os.environ, ids, clear=True):
            self.util.generate_certificates()
        self.util.generate_certificate.assert_called_once_with('ORDER-1', 'Example')
        self.assertEqual(self.util.send_certificate_email.call_args.kwargs['attachment_name'],
                         'Example Attendee.pdf')
        self.assertEqual(self.util.send_certificate_email.call_args.kwargs['recipients'],
                         ['buyer@example.invalid'])

    def test_print_emails_shows_the_email_without_sending(self):
        self.util.gmail_service = Mock()
        self.util.print_emails = True
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            try:
                os.chdir(directory)
                with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(output):
                    self.util.send_certificate_email('The subject', 'Sender', 'The plain body',
                                                     '<p>html</p>', 'sender@example.invalid',
                                                     ['a@example.invalid'], 'file-id',
                                                     attachment_name='Example Speaker.pdf')
                self.assertFalse(Path('email_sent_certificates.txt').exists())
            finally:
                os.chdir(previous)
        self.util.gmail_service.users.assert_not_called()
        for expected in ('NOT SENT', 'To: a@example.invalid', 'Subject: The subject',
                         'Attachment: Example Speaker.pdf', 'The plain body'):
            self.assertIn(expected, output.getvalue())

    def test_print_emails_wins_over_the_send_switch(self):
        self.util.gmail_service = Mock()
        self.util.print_emails = True
        output = io.StringIO()
        with patch.dict(os.environ, {'SEND_CERTIFICATE_EMAILS': 'yes'}, clear=True), \
                contextlib.redirect_stdout(output):
            self.util.send_certificate_email('The subject', 'Sender', 'The plain body', '<p>html</p>',
                                             'sender@example.invalid', ['a@example.invalid'], 'file-id')
        self.util.gmail_service.users.assert_not_called()
        self.assertIn('NOT SENT', output.getvalue())

    def test_sample_refuses_to_send_and_needs_a_positive_number(self):
        self.util.pretix_wrapper = Mock()
        self.util.generate_certificate = Mock()
        with patch.dict(os.environ, {'SEND_CERTIFICATE_EMAILS': 'yes'}, clear=True):
            with self.assertRaisesRegex(ValueError, 'cannot send'):
                self.util.generate_certificates(sample_per_ticket=1)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, '1 or more'):
                self.util.generate_certificates(sample_per_ticket=0)
        self.util.pretix_wrapper.get_orders.assert_not_called()
        self.util.generate_certificate.assert_not_called()

    def test_sample_with_print_emails_runs_with_the_send_switch_on(self):
        self.util.pretix_wrapper = Mock()
        self.util.pretix_wrapper.get_orders.return_value = [
            {'testmode': False, 'status': 'p', 'email': 'a@example.invalid',
             'payments': [{'state': 'confirmed'}],
             'positions': [{'item': 1, 'order': 'G1', 'positionid': 1, 'attendee_name': 'Example',
                            'attendee_email': 'a@example.invalid', 'canceled': False}]}]
        self.util.generate_certificate = Mock()
        self.util.gmail_service = Mock()
        self.util.print_emails = True
        env = {'SEND_CERTIFICATE_EMAILS': 'yes', 'ITEM_ID_GENERAL_TICKET': '1',
               'ITEM_ID_SPEAKER_TICKET': '2', 'ITEM_ID_SPONSOR_TICKET': '3'}
        namespace.update(RECAP_URL='https://example.invalid/recap',
                         PLAYLIST_URL='https://example.invalid/playlist',
                         SURVEY_URL='https://example.invalid/survey')
        output = io.StringIO()
        try:
            with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(output):
                self.util.generate_certificates(sample_per_ticket=1)
        finally:
            namespace.update(RECAP_URL='', PLAYLIST_URL='', SURVEY_URL='')
        self.util.generate_certificate.assert_called_once()
        self.util.gmail_service.users.assert_not_called()
        self.assertIn('NOT SENT', output.getvalue())

    def run_main(self, argv, env):
        """Run the command line with a stand-in class; return (exit code, output, the stand-in)."""
        stand_in = Mock()
        output = io.StringIO()
        code = None
        with patch.dict(namespace, {'PyLadiesCon': Mock(return_value=stand_in)}), \
                patch('sys.argv', ['util.py'] + argv), patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                namespace['main']()
            except SystemExit as stop:
                code = stop.code
        return code, output.getvalue(), stand_in

    def test_command_line_refuses_unsafe_previews_before_doing_anything(self):
        on = {'SEND_CERTIFICATE_EMAILS': 'yes'}
        for argv, env in ((['attendees', '--sample', '2'], on),
                          (['attendees', '--sample', '0'], {}),
                          (['contributors', '--only', ' '], on)):
            code, _, stand_in = self.run_main(argv, env)
            self.assertEqual(code, 2, argv)
            stand_in.generate_certificates.assert_not_called()
            stand_in.generate_volunteer_speaker_certificates.assert_not_called()

    def test_command_line_says_which_mode_it_is_in(self):
        on = {'SEND_CERTIFICATE_EMAILS': 'yes'}
        code, output, stand_in = self.run_main(['attendees', '--sample', '2', '--print-emails'], on)
        self.assertIsNone(code)
        self.assertIn('Emails are printed, not sent.', output)
        self.assertNotIn('WILL be sent', output)
        self.assertIs(stand_in.print_emails, True)
        stand_in.generate_certificates.assert_called_once_with(sample_per_ticket=2)
        code, output, stand_in = self.run_main(['contributors', '--range', 'Sheet1!A2:C'], on)
        self.assertIn('Emails WILL be sent.', output)
        stand_in.generate_volunteer_speaker_certificates.assert_called_once_with('Sheet1!A2:C', None)
        code, output, stand_in = self.run_main(['attendees'], {})
        self.assertIn('Emails are off', output)

    def test_blank_only_range_and_semicolon_only_role_are_rejected(self):
        self.util.gsheets_service = Mock()
        get = self.util.gsheets_service.spreadsheets().values().get().execute
        self.util.generate_certificate = Mock()
        self.util.send_certificate_email = Mock()
        get.return_value = {'values': [['One', 'one@example.invalid', 'Speaker']]}
        with self.assertRaisesRegex(ValueError, '--only needs a sheet range'):
            self.util.generate_volunteer_speaker_certificates('Sheet1!A2:C', '')
        get.return_value = {'values': [['One', 'one@example.invalid', ' ; ']]}
        with self.assertRaisesRegex(ValueError, 'Sheet row 2 needs a role'):
            self.util.generate_volunteer_speaker_certificates('Sheet1!A2:C')
        self.util.generate_certificate.assert_not_called()
        self.util.send_certificate_email.assert_not_called()

    def test_email_is_disabled_by_default(self):
        self.util.gmail_service = Mock()
        with patch.dict(os.environ, {}, clear=True):
            self.util.send_certificate_email('subject', 'sender', 'plain', 'html',
                                             'sender@example.invalid', [], 'test')
        self.util.gmail_service.users.assert_not_called()

    def test_missing_configuration_fails_clearly(self):
        namespace['STATS_SHEETS_ID'] = ''
        with self.assertRaisesRegex(ValueError, 'STATS_SHEETS_ID'):
            self.util.generate_volunteer_speaker_certificates()
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'ITEM_ID_GENERAL_TICKET'):
                namespace['ticket_id']('ITEM_ID_GENERAL_TICKET')


if __name__ == '__main__':
    unittest.main()
