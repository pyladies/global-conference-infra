"""Offline checks; no Google authorization, Pretix requests, or email delivery."""
import ast
import hashlib
import os
from pathlib import Path
import tempfile
from textwrap import dedent
import unittest
from unittest.mock import Mock, patch


# Load the actual functions without importing optional Google client libraries.
tree = ast.parse(Path(__file__).with_name('util.py').read_text())
namespace = dict(os=os, Path=Path, hashlib=hashlib, dedent=dedent)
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
                         ('Example Person', 'Speaker and Volunteer'))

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
