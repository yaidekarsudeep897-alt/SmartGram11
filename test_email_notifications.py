import os
import sqlite3
import unittest
from unittest.mock import patch

import notification_service


class CentralEmailNotificationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys = ON')
        self.db.execute('CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, role TEXT, panchayat_id INTEGER, account_status TEXT DEFAULT \'active\')')
        migration = os.path.join(os.path.dirname(__file__), 'migrations', '015_central_email_notifications.sql')
        with open(migration, encoding='utf-8') as file:
            self.db.executescript(file.read())
        self.db.execute("INSERT INTO users (id, name, email, role, panchayat_id) VALUES (1, 'Ravi', 'ravi@example.test', 'citizen', 7)")
        self.settings = {'MAIL_ENABLED': True}

    def tearDown(self):
        self.db.close()

    def test_dispatch_is_idempotent_and_records_smtp_acceptance(self):
        with patch('email_service.send_notification_email') as send:
            first = notification_service.dispatch_email(
                self.db, self.settings, event_key='complaint:41:status:Pending:In Progress',
                event_type='COMPLAINT_STATUS_UPDATED', recipient_email='ravi@example.test',
                recipient_user_id=1, recipient_name='Ravi', related_type='complaint',
                related_id=41, title='Complaint in progress', description='Repair work started.',
                status='In Progress',
            )
            repeated = notification_service.dispatch_email(
                self.db, self.settings, event_key='complaint:41:status:Pending:In Progress',
                event_type='COMPLAINT_STATUS_UPDATED', recipient_email='ravi@example.test',
                recipient_user_id=1, recipient_name='Ravi', related_type='complaint',
                related_id=41, title='Complaint in progress', description='Repair work started.',
            )
        self.assertEqual(first, 'SENT')
        self.assertEqual(repeated, 'SENT')
        self.assertEqual(send.call_count, 1)
        record = self.db.execute('SELECT * FROM email_notifications').fetchone()
        self.assertEqual(record['delivery_status'], 'SENT')
        self.assertEqual(record['attempt_count'], 1)
        self.assertEqual(record['sent_at'] is not None, True)

    def test_smtp_failure_is_recorded_and_can_be_retried(self):
        with patch('email_service.send_notification_email', side_effect=OSError('offline')) as send:
            status = notification_service.dispatch_email(
                self.db, self.settings, event_key='feedback:9:submitted',
                event_type='FEEDBACK_SUBMITTED', recipient_email='ravi@example.test',
                recipient_user_id=1, title='New feedback', description='A feedback record was submitted.',
            )
            self.assertEqual(status, 'FAILED')
            send.side_effect = None
            retry = notification_service.attempt_email_delivery(self.db, self.settings, 1, force=True)
        self.assertEqual(retry, 'SENT')
        record = self.db.execute('SELECT delivery_status, attempt_count FROM email_notifications WHERE id = 1').fetchone()
        self.assertEqual(record['delivery_status'], 'SENT')
        self.assertEqual(record['attempt_count'], 2)

    def test_optional_preferences_do_not_suppress_essential_events(self):
        self.db.execute("INSERT INTO email_notification_preferences (user_id, scheme_updates) VALUES (1, 0)")
        with patch('email_service.send_notification_email') as send:
            optional = notification_service.dispatch_email(
                self.db, self.settings, event_key='scheme:2:published:1',
                event_type='SCHEME_PUBLISHED', recipient_email='ravi@example.test',
                recipient_user_id=1, title='Scheme published', description='New scheme.',
                preference='scheme_updates',
            )
            essential = notification_service.dispatch_email(
                self.db, self.settings, event_key='complaint:41:registered:1',
                event_type='COMPLAINT_REGISTERED', recipient_email='ravi@example.test',
                recipient_user_id=1, title='Complaint registered', description='Complaint received.',
            )
        self.assertEqual(optional, 'SKIPPED')
        self.assertEqual(essential, 'SENT')
        send.assert_called_once()

    def test_invalid_address_is_skipped_without_claiming_delivery(self):
        with patch('email_service.send_notification_email') as send:
            status = notification_service.dispatch_email(
                self.db, self.settings, event_key='bad:recipient',
                event_type='SECURITY_CHANGE', recipient_email='not-an-email',
                title='Security update', description='Security settings changed.',
            )
        self.assertEqual(status, 'SKIPPED')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM email_notifications').fetchone()[0], 0)
        send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
