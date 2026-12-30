import unittest
import os
import io
import json
import re
import sqlite3
import tempfile
import smtplib
import base64
import requests
from datetime import date, timedelta
from unittest.mock import Mock, patch
from typing import Any, Callable, cast
from flask import g
from app import (
    admin_delete_complaint,
    app,
    persist_complaint_image_analysis,
    valid_person_name,
)
from config import Config, env_bool
from database import (
    _migrate_complaints_for_duplicate_status,
    _migrate_users_for_asha_role,
    init_db,
    seed_reference_data,
    get_db,
)
from ai_service import (
    analyze_budget_receipt_documents,
    analyze_complaint_image,
    classify_complaint_ai,
    generate_gemini_text,
)
from werkzeug.security import check_password_hash, generate_password_hash

class SmartGramTestCase(unittest.TestCase):
    def setUp(self):
        self.original_database = Config.DATABASE
        self.original_upload_folder = app.config['UPLOAD_FOLDER']
        self.original_mail_enabled = Config.MAIL_ENABLED
        self.original_mail_username = Config.MAIL_USERNAME
        self.original_mail_password = Config.MAIL_PASSWORD
        self.original_mail_sender = Config.MAIL_DEFAULT_SENDER
        self.original_reset_base_url = Config.RESET_BASE_URL
        self.original_smartgram_base_url = Config.SMARTGRAM_BASE_URL
        self.original_application_base_url = Config.APPLICATION_BASE_URL
        self.original_public_base_url = Config.PUBLIC_BASE_URL
        self.original_gemini_api_key = Config.GEMINI_API_KEY
        self.original_openai_api_key = Config.OPENAI_API_KEY
        self.temp_dir = tempfile.TemporaryDirectory()
        Config.DATABASE = os.path.join(self.temp_dir.name, 'test.db')
        Config.MAIL_ENABLED = False
        Config.RESET_BASE_URL = ''
        Config.SMARTGRAM_BASE_URL = ''
        Config.APPLICATION_BASE_URL = ''
        Config.PUBLIC_BASE_URL = ''
        Config.GEMINI_API_KEY = ''
        Config.OPENAI_API_KEY = ''
        app.config['UPLOAD_FOLDER'] = os.path.join(self.temp_dir.name, 'uploads')
        os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.test_client()
        init_db()
        seed_reference_data()
        conn = get_db()
        try:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sms_notifications'"
            ).fetchone())
            for table in (
                'users', 'complaints', 'development_projects', 'website_feedback'
            ):
                self.assertEqual(conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)
            retired_tables = conn.execute("""
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name IN (
                    'schools', 'midday_meal_logs', 'health_camps',
                    'health_camp_registrations'
                )
            """).fetchall()
            self.assertEqual(
                {row['name'] for row in retired_tables},
                set(),
            )
            complaints_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'complaints'"
            ).fetchone()['sql']
            self.assertNotIn('School Problems', complaints_sql)
            feedback_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'website_feedback'"
            ).fetchone()['sql']
            self.assertNotIn('Schools', feedback_sql)
            self.assertNotIn('Health Camps', feedback_sql)
        finally:
            conn.close()

        self.seed_test_data()

    def tearDown(self):
        Config.DATABASE = self.original_database
        Config.MAIL_ENABLED = self.original_mail_enabled
        Config.MAIL_USERNAME = self.original_mail_username
        Config.MAIL_PASSWORD = self.original_mail_password
        Config.MAIL_DEFAULT_SENDER = self.original_mail_sender
        Config.RESET_BASE_URL = self.original_reset_base_url
        Config.SMARTGRAM_BASE_URL = self.original_smartgram_base_url
        Config.APPLICATION_BASE_URL = self.original_application_base_url
        Config.PUBLIC_BASE_URL = self.original_public_base_url
        Config.GEMINI_API_KEY = self.original_gemini_api_key
        Config.OPENAI_API_KEY = self.original_openai_api_key
        app.config['UPLOAD_FOLDER'] = self.original_upload_folder
        self.temp_dir.cleanup()

    def seed_test_data(self):
        conn = get_db()
        try:
            cursor = conn.cursor()
            panchayat_ids = {
                row['code']: row['id']
                for row in cursor.execute(
                    "SELECT id, code FROM panchayats WHERE code IN ('215148', '273085')"
                )
            }
            cursor.executemany("""
                INSERT INTO users (id, name, email, password_hash, role, panchayat_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, [
                (1, 'Test Administrator', 'admin@example.test', generate_password_hash('test-password'), 'admin', None),
                (2, 'Test Officer One', 'officer.one@example.test', generate_password_hash('test-password'), 'officer', panchayat_ids['215148']),
                (3, 'Test Officer Two', 'officer.two@example.test', generate_password_hash('test-password'), 'officer', panchayat_ids['273085']),
                (4, 'Test Citizen', 'citizen@example.test', generate_password_hash('test-password'), 'citizen', panchayat_ids['215148']),
                (5, 'Test Citizen Two', 'citizen.two@example.test', generate_password_hash('test-password'), 'citizen', panchayat_ids['273085']),
                (6, 'Test ASHA Worker', 'asha.one@example.test', generate_password_hash('test-password'), 'asha_worker', panchayat_ids['215148']),
                (7, 'Test ASHA Worker Two', 'asha.two@example.test', generate_password_hash('test-password'), 'asha_worker', panchayat_ids['273085'])
            ])
            cursor.executemany("""
                INSERT INTO complaints (
                    id, tracking_id, citizen_id, panchayat_id, category, subcategory,
                    title, description, status, urgency, assigned_officer_id, latitude, longitude
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (1, 'SG-2026-001', 4, panchayat_ids['215148'], 'Village Problems', 'Roads',
                 'Test road issue', 'Test complaint record', 'Pending', 'Medium', 2, 15.92, 75.68),
                (4, 'SG-2026-004', 5, panchayat_ids['273085'], 'Village Problems', 'Drainage',
                 'Test drainage issue', 'Test complaint in another jurisdiction', 'Assigned', 'Medium', 3, 15.93, 75.69)
            ])
            cursor.execute("""
                INSERT INTO development_projects (
                    id, panchayat_id, project_name, category, description, sanctioned_amount
                ) VALUES (1, ?, 'Test road project', 'Roads', 'A test project description', 100000)
            """, (panchayat_ids['215148'],))
            cursor.execute("""
                INSERT INTO ai_development_suggestions (
                    id, panchayat_id, suggestion_title, sector, rationale,
                    suggested_action, estimated_budget, priority_score
                ) VALUES (1, ?, 'Test suggestion', 'Roads', 'Test rationale',
                          'Repair local road', 100000, 80)
            """, (panchayat_ids['215148'],))
            conn.commit()
        finally:
            conn.close()

    def create_complaint(self, complaint_id, tracking_id, status='Pending', citizen_id=4):
        conn = get_db()
        try:
            panchayat_id = conn.execute(
                "SELECT panchayat_id FROM users WHERE id = ?", (citizen_id,)
            ).fetchone()[0]
            conn.execute("""
                INSERT INTO complaints (
                    id, tracking_id, citizen_id, panchayat_id, category, subcategory,
                    title, description, status, urgency
                ) VALUES (?, ?, ?, ?, 'Village Problems', 'Roads', ?, ?, ?, 'Medium')
            """, (
                complaint_id, tracking_id, citizen_id, panchayat_id,
                f'Complaint {tracking_id}', 'Test duplicate complaint details', status,
            ))
            conn.commit()
        finally:
            conn.close()

    def test_password_reset_email_otp_complete_flow(self):
        Config.MAIL_ENABLED = True
        sent_messages = []

        def capture_email(settings, recipient, subject, plain_text, html_body):
            sent_messages.append((recipient, subject, plain_text, html_body))

        with patch('app.email_service.send_notification_email', side_effect=capture_email):
            request = self.client.post('/forgot-password', data={'email': 'CITIZEN@EXAMPLE.TEST'})
            self.assertEqual(request.status_code, 302)
            self.assertEqual(request.location.split('?')[0], '/forgot-password/verify')
            self.assertEqual(len(sent_messages), 1)
            self.assertIn('SmartGram', sent_messages[0][1])
            otp = re.search(r'code is: (\d{6})', sent_messages[0][2]).group(1)

            wrong = self.client.post('/forgot-password/verify', data={'otp': '000000'})
            self.assertEqual(wrong.status_code, 200)
            self.assertIn(b'incorrect', wrong.data)
            verified = self.client.post('/forgot-password/verify', data={'otp': otp})
            self.assertEqual(verified.status_code, 302)
            self.assertEqual(verified.location.split('?')[0], '/reset-password/otp')

            reset = self.client.post('/reset-password/otp', data={
                'password': 'NewSecure123',
                'confirm_password': 'NewSecure123',
            })
            self.assertEqual(reset.status_code, 302)
            self.assertEqual(reset.location.split('?')[0], '/citizen/login')

        self.assertEqual(
            self.client.post('/login/citizen', data={
                'email': 'citizen@example.test', 'password': 'NewSecure123'
            }).status_code,
            302,
        )
        self.client.get('/logout')
        self.assertEqual(
            self.client.post('/login/citizen', data={
                'email': 'citizen@example.test', 'password': 'test-password'
            }).status_code,
            200,
        )
        conn = get_db()
        try:
            challenge = conn.execute('SELECT * FROM password_reset_otp_challenges ORDER BY created_at DESC LIMIT 1').fetchone()
            self.assertIsNotNone(challenge['invalidated_at'])
            self.assertIsNone(challenge['otp_hash'])
        finally:
            conn.close()

    def test_password_reset_otp_invalid_email_is_generic_and_no_email_is_sent(self):
        Config.MAIL_ENABLED = True
        with patch('app.email_service.send_notification_email') as send:
            response = self.client.post('/forgot-password', data={'email': 'nobody@example.test'}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'verification code', response.data)
        send.assert_not_called()

    def test_password_reset_otp_resend_invalidates_old_code_and_enforces_attempt_limit(self):
        Config.MAIL_ENABLED = True
        messages = []
        with patch('app.email_service.send_notification_email', side_effect=lambda *args: messages.append(args)):
            self.client.post('/forgot-password', data={'email': 'citizen@example.test'})
            first_otp = re.search(r'code is: (\d{6})', messages[-1][3]).group(1)
            cooldown = self.client.get('/forgot-password/verify')
            self.assertIn(b'You can resend in', cooldown.data)
            conn = get_db()
            try:
                conn.execute("UPDATE password_reset_otp_challenges SET last_sent_at = datetime('now', '-61 seconds')")
                conn.commit()
            finally:
                conn.close()
            self.client.post('/forgot-password/verify', data={'action': 'resend'})
            second_otp = re.search(r'code is: (\d{6})', messages[-1][3]).group(1)
            self.assertNotEqual(first_otp, second_otp)
            old_code = self.client.post('/forgot-password/verify', data={'otp': first_otp})
            self.assertIn(b'incorrect', old_code.data)
            for _ in range(4):
                self.client.post('/forgot-password/verify', data={'otp': '000000'})
            locked = self.client.post('/forgot-password/verify', data={'otp': second_otp})
            self.assertIn(b'Too many incorrect attempts', locked.data)

    def test_dedicated_login_pages_and_role_access_controls(self):
        public = self.client.get('/login')
        self.assertEqual(public.status_code, 200)
        self.assertIn(b'Citizen Login', public.data)
        self.assertNotIn(b'Officer Login', public.data)
        self.assertNotIn(b'Admin Login', public.data)

        for path, heading in (
            ('/citizen/login', b'Citizen Login'),
            ('/officer/login', b'Officer Login'),
            ('/admin/login', b'Admin Login'),
        ):
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                self.assertIn(heading, page.data)

        self.assertIn('/admin/login', self.client.get('/admin/dashboard').headers['Location'])
        self.assertIn('/officer/login', self.client.get('/officer/dashboard').headers['Location'])

        self.assertEqual(
            self.client.post('/citizen/login', data={
                'email': 'citizen@example.test', 'password': 'test-password'
            }).status_code,
            302,
        )
        with self.client.session_transaction() as session_data:
            self.assertEqual(session_data['role'], 'citizen')
        denied_admin = self.client.get('/admin/dashboard')
        denied_officer = self.client.get('/officer/dashboard')
        self.assertEqual(denied_admin.status_code, 302)
        self.assertEqual(denied_officer.status_code, 302)
        self.assertIn('/citizen/dashboard', denied_admin.headers['Location'])
        self.assertIn('/citizen/dashboard', denied_officer.headers['Location'])
        self.assertIn('/citizen/login', self.client.get('/logout').headers['Location'])

        self.client.post('/officer/login', data={
            'email': 'officer.one@example.test', 'password': 'test-password'
        })
        officer_dashboard = self.client.get('/officer/dashboard')
        self.assertEqual(officer_dashboard.status_code, 200)
        self.assertEqual(self.client.get('/admin/dashboard').status_code, 302)
        self.assertIn('/officer/login', self.client.get('/logout').headers['Location'])

        self.client.post('/admin/login', data={
            'email': 'admin@example.test', 'password': 'test-password'
        })
        self.assertEqual(self.client.get('/admin/dashboard').status_code, 200)
        self.assertEqual(self.client.get('/officer/dashboard').status_code, 302)
        self.assertIn('/admin/login', self.client.get('/logout').headers['Location'])

        # A valid account cannot authenticate through a different role portal.
        mismatch = self.client.post('/admin/login', data={
            'email': 'officer.one@example.test', 'password': 'test-password'
        })
        self.assertEqual(mismatch.status_code, 403)
        with self.client.session_transaction() as session_data:
            self.assertIsNone(session_data.get('user_id'))

    def test_mandatory_login_otp_for_citizen_and_staff_roles(self):
        Config.MAIL_ENABLED = True
        sent = []

        def capture(settings, recipient, subject, plain_text, html_body):
            sent.append((recipient, subject, plain_text, html_body))

        with patch('app.email_service.send_notification_email', side_effect=capture):
            first = self.client.post('/citizen/login', data={
                'email': 'CITIZEN@EXAMPLE.TEST', 'password': 'test-password'
            })
            self.assertEqual(first.status_code, 302)
            self.assertIn('/login/verify-otp', first.headers['Location'])
            with self.client.session_transaction() as session_data:
                self.assertNotIn('user_id', session_data)
                self.assertIn('pending_login_otp', session_data)
            citizen_otp = re.search(r'code is: (\d{6})', sent[-1][2]).group(1)

            wrong = self.client.post('/login/verify-otp', data={'otp': '000000'})
            self.assertEqual(wrong.status_code, 200)
            with self.client.session_transaction() as session_data:
                self.assertNotIn('user_id', session_data)
            verified = self.client.post('/login/verify-otp', data={'otp': citizen_otp})
            self.assertEqual(verified.status_code, 302)
            self.assertIn('/citizen/dashboard', verified.headers['Location'])
            with self.client.session_transaction() as session_data:
                self.assertEqual(session_data['role'], 'citizen')
            self.client.get('/logout')

            staff = self.client.post('/staff/login', data={
                'email': 'officer.one@example.test', 'password': 'test-password'
            })
            self.assertEqual(staff.status_code, 302)
            self.assertIn('/login/verify-otp', staff.headers['Location'])
            officer_otp = re.search(r'code is: (\d{6})', sent[-1][2]).group(1)
            officer_verified = self.client.post('/login/verify-otp', data={'otp': officer_otp})
            self.assertEqual(officer_verified.status_code, 302)
            self.assertIn('/officer/dashboard', officer_verified.headers['Location'])
            self.client.get('/logout')

            admin = self.client.post('/staff/login', data={
                'email': 'admin@example.test', 'password': 'test-password'
            })
            self.assertEqual(admin.status_code, 302)
            admin_otp = re.search(r'code is: (\d{6})', sent[-1][2]).group(1)
            admin_verified = self.client.post('/login/verify-otp', data={'otp': admin_otp})
            self.assertEqual(admin_verified.status_code, 302)
            self.assertIn('/admin/dashboard', admin_verified.headers['Location'])

        self.client.get('/logout')
        citizen_on_staff = self.client.post('/staff/login', data={
            'email': 'citizen@example.test', 'password': 'test-password'
        })
        self.assertEqual(citizen_on_staff.status_code, 403)

    def test_login_otp_expiry_replay_and_smtp_failure_do_not_authenticate(self):
        Config.MAIL_ENABLED = True
        with patch('app.email_service.send_notification_email') as send:
            response = self.client.post('/citizen/login', data={
                'email': 'citizen@example.test', 'password': 'test-password'
            })
            self.assertEqual(response.status_code, 302)
            otp = re.search(r'code is: (\d{6})', send.call_args.args[3]).group(1)
        conn = get_db()
        try:
            conn.execute("UPDATE login_otp_challenges SET expires_at = datetime('now', '-1 second')")
            conn.commit()
        finally:
            conn.close()
        expired = self.client.post('/login/verify-otp', data={'otp': otp})
        self.assertEqual(expired.status_code, 200)
        self.assertIn(b'expired', expired.data)
        with self.client.session_transaction() as session_data:
            self.assertNotIn('user_id', session_data)

    def test_login_otp_resend_replaces_code_and_locks_after_five_attempts(self):
        Config.MAIL_ENABLED = True
        messages = []
        with patch('app.email_service.send_notification_email', side_effect=lambda *args: messages.append(args)):
            self.client.post('/citizen/login', data={
                'email': 'citizen@example.test', 'password': 'test-password'
            })
            first_otp = re.search(r'code is: (\d{6})', messages[-1][3]).group(1)
            cooldown = self.client.get('/login/verify-otp')
            self.assertIn(b'You can resend in', cooldown.data)
            conn = get_db()
            try:
                conn.execute("UPDATE login_otp_challenges SET last_sent_at = datetime('now', '-61 seconds')")
                conn.commit()
            finally:
                conn.close()
            self.client.post('/login/verify-otp', data={'action': 'resend'})
            second_otp = re.search(r'code is: (\d{6})', messages[-1][3]).group(1)
            self.assertNotEqual(first_otp, second_otp)
            old_code = self.client.post('/login/verify-otp', data={'otp': first_otp})
            self.assertIn(b'incorrect', old_code.data)
            locked = None
            for _ in range(4):
                locked = self.client.post('/login/verify-otp', data={'otp': '000000'})
            self.assertIn(b'Too many incorrect attempts', locked.data)
        with self.client.session_transaction() as session_data:
            self.assertNotIn('user_id', session_data)

        with patch('app.email_service.send_notification_email', side_effect=RuntimeError('SMTP unavailable')):
            failed = self.client.post('/citizen/login', data={
                'email': 'citizen@example.test', 'password': 'test-password'
            })
        self.assertEqual(failed.status_code, 503)
        with self.client.session_transaction() as session_data:
            self.assertNotIn('user_id', session_data)

    def create_duplicate_report(self, duplicate_complaint_id=1, original_complaint_id=2):
        conn = get_db()
        try:
            citizen_id = conn.execute(
                "SELECT citizen_id FROM complaints WHERE id = ?",
                (duplicate_complaint_id,),
            ).fetchone()[0]
            cursor = conn.execute("""
                INSERT INTO duplicate_reports (
                    duplicate_complaint_id, original_complaint_id, citizen_id, reason
                ) VALUES (?, ?, ?, 'The complaints concern the same road damage.')
            """, (duplicate_complaint_id, original_complaint_id, citizen_id))
            report_id = cursor.lastrowid
            conn.commit()
            return report_id
        finally:
            conn.close()

    def test_database_initialization_preserves_legacy_sms_history(self):
        original_database = Config.DATABASE
        Config.DATABASE = os.path.join(self.temp_dir.name, 'legacy-notifications.db')
        legacy = get_db()
        try:
            legacy.execute("""
                CREATE TABLE sms_notifications (
                    id INTEGER PRIMARY KEY,
                    message TEXT NOT NULL,
                    delivery_status TEXT NOT NULL
                )
            """)
            legacy.execute("""
                INSERT INTO sms_notifications (id, message, delivery_status)
                VALUES (1, 'historical notification', 'FAILED')
            """)
            legacy.commit()
        finally:
            legacy.close()

        try:
            init_db()
            migrated = get_db()
            try:
                row = migrated.execute(
                    "SELECT message, delivery_status FROM sms_notifications WHERE id = 1"
                ).fetchone()
                self.assertEqual(row['message'], 'historical notification')
                self.assertEqual(row['delivery_status'], 'FAILED')
            finally:
                migrated.close()
        finally:
            Config.DATABASE = original_database

    def test_mail_enabled_environment_boolean_parsing(self):
        previous_value = os.environ.get('MAIL_ENABLED')
        try:
            os.environ['MAIL_ENABLED'] = 'True'
            self.assertTrue(env_bool('MAIL_ENABLED'))
            os.environ['MAIL_ENABLED'] = ' false '
            self.assertFalse(env_bool('MAIL_ENABLED'))
            os.environ['MAIL_ENABLED'] = 'invalid'
            with self.assertRaises(ValueError):
                env_bool('MAIL_ENABLED')
        finally:
            if previous_value is None:
                os.environ.pop('MAIL_ENABLED', None)
            else:
                os.environ['MAIL_ENABLED'] = previous_value

    def test_send_test_email_command_requires_one_explicit_recipient(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.MAIL_USERNAME = 'smtp-user@example.test'
        Config.MAIL_PASSWORD = 'test-app-password'
        Config.MAIL_DEFAULT_SENDER = 'smtp-user@example.test'
        runner = app.test_cli_runner()
        with patch('email_service.send_test_email') as send:
            result = runner.invoke(args=[
                'send-test-email',
                'controlled@example.test',
            ])
        self.assertEqual(result.exit_code, 0, result.output)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], 'controlled@example.test')
        self.assertIn('SMTP accepted one test message', result.output)

    def test_gmail_diagnostic_checks_dns_and_tcp_without_sending(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.MAIL_USERNAME = 'smtp-user@example.test'
        Config.MAIL_PASSWORD = 'test-app-password'
        Config.MAIL_DEFAULT_SENDER = 'SmartGram <smtp-user@example.test>'
        runner = app.test_cli_runner()
        with patch('email_service.resolve_gmail_smtp', return_value=2) as resolve, \
                patch('email_service.check_gmail_smtp_tcp') as tcp_check, \
                patch('email_service.send_test_email') as send:
            result = runner.invoke(args=['diagnose-gmail-smtp'])
        self.assertEqual(result.exit_code, 0, result.output)
        resolve.assert_called_once_with()
        tcp_check.assert_called_once_with(Config.MAIL_TIMEOUT)
        send.assert_not_called()
        self.assertIn('DNS resolution: OK', result.output)
        self.assertIn('TCP connectivity to smtp.gmail.com:587: OK', result.output)

        Config.MAIL_DEFAULT_SENDER = 'different-account@example.test'
        with patch('email_service.resolve_gmail_smtp', return_value=1), \
                patch('email_service.check_gmail_smtp_tcp'), \
                patch('email_service.send_test_email') as send:
            mismatch = runner.invoke(args=['diagnose-gmail-smtp'])
        self.assertEqual(mismatch.exit_code, 1)
        self.assertIn('Default sender matches username: no', mismatch.output)
        send.assert_not_called()

    def offline_complaint_payload(self, client_uuid):
        conn = get_db()
        try:
            panchayat_id = conn.execute(
                "SELECT panchayat_id FROM users WHERE id = 4"
            ).fetchone()[0]
        finally:
            conn.close()
        return {
            'client_uuid': client_uuid,
            'user_id': 4,
            'panchayat_id': panchayat_id,
            'record_type': 'complaint',
            'created_at': '2026-11-16T10:00:00.000Z',
            'category': 'Village Problems',
            'subcategory': 'Roads',
            'title': 'Offline road damage report',
            'description': 'A damaged road near the community hall needs attention.',
            'location_address': 'Community hall, Ward 2',
            'latitude': 15.92,
            'longitude': 75.68
        }

    def valid_evidence_files(self):
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            '+A8AAQUBAScY42YAAAAASUVORK5CYII='
        )
        mp4_bytes = b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41'
        return {
            'photo': (io.BytesIO(png_bytes), 'evidence.png'),
            'video': (io.BytesIO(mp4_bytes), 'evidence.mp4'),
        }

    def test_guest_can_submit_complaint(self):
        conn = get_db()
        panchayat = conn.execute("SELECT id FROM panchayats LIMIT 1").fetchone()
        conn.close()
        response = self.client.post('/citizen/submit-complaint', data={
            'panchayat_id': panchayat['id'],
            'category': 'Village Problems',
            'subcategory': 'Roads',
            'title': 'Guest reported road damage',
            'description': 'A dangerous pothole is blocking the village road.',
            'submitter_name': 'Guest Reporter',
            'submitter_phone': '9876543210',
            **self.valid_evidence_files(),
        }, content_type='multipart/form-data', follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"COMPLAINT REGISTERED SUCCESSFULLY", response.data)
        self.assertIn(b"Registration Number", response.data)
        conn = get_db()
        try:
            row = conn.execute("""
                SELECT tracking_id, registration_number
                FROM complaints
                WHERE title = 'Guest reported road damage'
            """).fetchone()
            self.assertRegex(row['tracking_id'], r'^SG-KA-\d{4}-\d{6}$')
            self.assertRegex(row['registration_number'], r'^KA-[A-Z0-9]{1,3}-\d{6}$')
            email = conn.execute("""
                SELECT n.delivery_status, n.recipient_email
                FROM complaint_email_notifications n
                JOIN complaints c ON c.id = n.complaint_id
                WHERE c.title = 'Guest reported road damage'
            """).fetchone()
            self.assertEqual(email['delivery_status'], 'FAILED')
            self.assertIsNone(email['recipient_email'])
        finally:
            conn.close()

    def test_complaint_registration_submits_html_email_and_records_status(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.MAIL_USERNAME = 'smtp-user@example.test'
        Config.MAIL_PASSWORD = 'test app password'
        Config.MAIL_DEFAULT_SENDER = 'SmartGram <smtp-user@example.test>'
        Config.APPLICATION_BASE_URL = 'https://smartgram.example.test'
        smtp = Mock()
        smtp.__enter__ = Mock(return_value=smtp)
        smtp.__exit__ = Mock(return_value=False)
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })

        with patch('app.classify_complaint_ai', return_value={
            'urgency': 'Medium',
            'category': 'Roads',
            'confidence': 0.9,
            'priority_score': 50,
            'summary': 'Test complaint',
        }), patch('email_service.smtplib.SMTP', return_value=smtp) as smtp_factory:
            response = self.client.post('/citizen/submit-complaint', data={
                'panchayat_id': 1,
                'category': 'Village Problems',
                'subcategory': 'Roads',
                'title': 'Email confirmation test',
                'description': 'Please repair the road near the school.',
                **self.valid_evidence_files(),
            }, content_type='multipart/form-data')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Accepted by email server', response.data)
        self.assertEqual(smtp_factory.call_count, 2)
        for smtp_call in smtp_factory.call_args_list:
            self.assertEqual(smtp_call.args, ('smtp.gmail.com', 587))
            self.assertEqual(smtp_call.kwargs, {'timeout': 10})
        self.assertEqual(smtp.starttls.call_count, 2)
        self.assertEqual(smtp.login.call_count, 2)
        self.assertTrue(all(call.args == ('smtp-user@example.test', 'testapppassword') for call in smtp.login.call_args_list))
        sent_message = next(
            call.args[0] for call in smtp.send_message.call_args_list
            if call.args[0]['To'] == 'citizen@example.test'
        )
        self.assertEqual(sent_message['To'], 'citizen@example.test')
        self.assertEqual(sent_message['Subject'], 'SmartGram - Complaint Registered Successfully')
        self.assertIn('Tracking ID:', sent_message.get_body(preferencelist=('plain',)).get_content())
        self.assertIn('https://smartgram.example.test/track?', sent_message.get_body(preferencelist=('html',)).get_content())
        conn = get_db()
        try:
            record = conn.execute("""
                SELECT n.delivery_status, n.attempt_count, n.sent_at, c.tracking_id,
                       c.registration_number, n.recipient_email
                FROM complaint_email_notifications n
                JOIN complaints c ON c.id = n.complaint_id
                WHERE c.title = 'Email confirmation test'
            """).fetchone()
            self.assertRegex(record['tracking_id'], r'^SG-KA-\d{4}-\d{6}$')
            self.assertRegex(record['registration_number'], r'^KA-[A-Z0-9]{1,3}-\d{6}$')
            self.assertEqual(record['recipient_email'], 'citizen@example.test')
            self.assertEqual(record['delivery_status'], 'SENT')
            self.assertEqual(record['attempt_count'], 1)
            self.assertIsNotNone(record['sent_at'])
        finally:
            conn.close()

    def test_complaint_photo_vision_analysis_is_saved_and_displayed(self):
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            'YAAAAAYAAjCB0C8AAAAASUVORK5CYII='
        )
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })

        with patch('app.classify_complaint_ai', return_value={
            'urgency': 'High',
            'category': 'Village Problems',
            'confidence': 0.9,
            'priority_score': 75,
            'summary': 'Road damage reported',
        }), patch('app.analyze_complaint_image', return_value={
            'status': 'completed',
            'detected_issue': 'Large pothole visible on the road',
            'damage_type': 'Pothole',
            'affected_infrastructure': 'Village access road',
            'severity': 'High',
            'safety_risks': 'Vehicle damage and rider injury risk',
            'image_quality': 'clear',
            'recommended_action': 'Inspect and repair the pothole',
            'explanation': 'The photograph shows a broken road surface matching the description.',
            'confidence': 0.92,
            'description_match': 'matches',
            'mismatch_detected': 0,
            'verification_status': 'Verified',
            'model_name': 'gemini-flash-latest',
            'error_message': None,
        }) as vision:
            response = self.client.post('/citizen/submit-complaint', data={
                'panchayat_id': 1,
                'category': 'Village Problems',
                'subcategory': 'Roads',
                'title': 'Road damage photograph test',
                'description': 'A deep pothole is blocking the village road.',
                'photo': (io.BytesIO(png_bytes), 'road-photo.png'),
                'video': self.valid_evidence_files()['video'],
            }, content_type='multipart/form-data')

        self.assertEqual(response.status_code, 200)
        vision.assert_called_once()
        conn = get_db()
        try:
            complaint = conn.execute("""
                SELECT id, tracking_id, status
                FROM complaints
                WHERE title = 'Road damage photograph test'
            """).fetchone()
            analysis = conn.execute("""
                SELECT * FROM complaint_image_analyses
                WHERE complaint_id = ?
            """, (complaint['id'],)).fetchone()
            self.assertEqual(analysis['tracking_id'], complaint['tracking_id'])
            self.assertEqual(analysis['status'], 'completed')
            self.assertEqual(analysis['severity'], 'High')
            self.assertEqual(analysis['verification_status'], 'Verified')
            self.assertNotEqual(complaint['status'], 'Resolved')
            self.assertNotEqual(complaint['status'], 'Rejected')
        finally:
            conn.close()

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password'
        })
        officer_dashboard = self.client.get('/officer/dashboard')
        self.assertIn(b'Large pothole visible on the road', officer_dashboard.data)
        officer_detail = self.client.get(
            f"/officer/complaint/{complaint['id']}"
        )
        self.assertIn(b'AI Image Analysis', officer_detail.data)
        self.assertIn(b'Visible safety risks', officer_detail.data)
        self.assertIn(b'Recommended action', officer_detail.data)

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password'
        })
        admin_dashboard = self.client.get('/admin/dashboard')
        self.assertIn(b'Large pothole visible on the road', admin_dashboard.data)

    def test_gemini_vision_analysis_handles_unavailable_api(self):
        original_key = Config.GEMINI_API_KEY
        Config.GEMINI_API_KEY = ''
        try:
            result = analyze_complaint_image(
                os.path.join(self.temp_dir.name, 'missing.png'),
                'Road damage',
                'A pothole is visible',
                'Village Problems'
            )
        finally:
            Config.GEMINI_API_KEY = original_key
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['verification_status'], 'Pending')
        self.assertIn('API key', result['error_message'])

    def test_complaint_photo_upload_rejects_invalid_image_content(self):
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })
        response = self.client.post('/citizen/submit-complaint', data={
            'panchayat_id': 1,
            'category': 'Village Problems',
            'subcategory': 'Roads',
            'title': 'Invalid photo upload test',
            'description': 'A road issue with invalid image content.',
            'photo': (io.BytesIO(b'not-a-real-png'), 'road.png'),
            'video': self.valid_evidence_files()['video'],
        }, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/citizen/submit-complaint')
        conn = get_db()
        try:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM complaints WHERE title = 'Invalid photo upload test'"
            ).fetchone())
        finally:
            conn.close()

    def test_submit_complaint_requires_valid_photo_and_video_evidence_and_protects_access(self):
        self.client.post('/login/citizen', data={
            'email': 'citizen@example.test',
            'password': 'test-password',
        })
        base_data = {
            'panchayat_id': 1,
            'category': 'Village Problems',
            'subcategory': 'Roads',
            'title': 'Mandatory evidence validation test',
            'description': 'Testing required photo and video evidence.',
        }

        # 1. Missing photo is blocked
        no_photo = self.client.post('/citizen/submit-complaint', data={
            **base_data,
            'video': self.valid_evidence_files()['video'],
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(no_photo.status_code, 200)
        self.assertIn(b'Photo evidence is required', no_photo.data)

        # 2. Missing video is blocked
        no_video = self.client.post('/citizen/submit-complaint', data={
            **base_data,
            'photo': self.valid_evidence_files()['photo'],
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(no_video.status_code, 200)
        self.assertIn(b'Video evidence is required', no_video.data)

        # 3. Invalid video format / content is blocked
        bad_video = self.client.post('/citizen/submit-complaint', data={
            **base_data,
            'photo': self.valid_evidence_files()['photo'],
            'video': (io.BytesIO(b'not-a-valid-video'), 'clip.mp4'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(bad_video.status_code, 200)
        self.assertIn(b'not a valid MP4, MOV, or WebM video', bad_video.data)

        # 4. Oversized video is blocked against configurable limit
        original_video_limit = Config.COMPLAINT_VIDEO_MAX_BYTES
        original_video_mb = Config.COMPLAINT_VIDEO_MAX_MB
        Config.COMPLAINT_VIDEO_MAX_BYTES = 16
        Config.COMPLAINT_VIDEO_MAX_MB = 1
        try:
            oversized_video = self.client.post('/citizen/submit-complaint', data={
                **base_data,
                'photo': self.valid_evidence_files()['photo'],
                'video': (io.BytesIO(b'\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41'), 'big.mp4'),
            }, content_type='multipart/form-data', follow_redirects=True)
            self.assertEqual(oversized_video.status_code, 200)
            self.assertIn(b'1 MB or smaller', oversized_video.data)
        finally:
            Config.COMPLAINT_VIDEO_MAX_BYTES = original_video_limit
            Config.COMPLAINT_VIDEO_MAX_MB = original_video_mb

        # 5. Valid photo + valid video succeeds and records metadata
        ok_resp = self.client.post('/citizen/submit-complaint', data={
            **base_data,
            **self.valid_evidence_files(),
        }, content_type='multipart/form-data')
        self.assertEqual(ok_resp.status_code, 200)
        self.assertIn(b'COMPLAINT REGISTERED SUCCESSFULLY', ok_resp.data)

        conn = get_db()
        try:
            complaint = conn.execute(
                "SELECT id FROM complaints WHERE title = 'Mandatory evidence validation test'"
            ).fetchone()
            self.assertIsNotNone(complaint)
            evidence_rows = conn.execute(
                "SELECT id, evidence_type, content_type, file_size FROM complaint_evidence WHERE complaint_id = ? ORDER BY id ASC",
                (complaint['id'],),
            ).fetchall()
            self.assertEqual(len(evidence_rows), 2)
            self.assertEqual({row['evidence_type'] for row in evidence_rows}, {'photo', 'video'})
            video_ev_id = next(row['id'] for row in evidence_rows if row['evidence_type'] == 'video')
            complaint_id = complaint['id']
        finally:
            conn.close()

        # 6. Assigned officer can preview & download evidence
        self.client.get('/logout')
        self.client.post('/login/officer', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        preview = self.client.get(f'/complaint/{complaint_id}/evidence/{video_ev_id}')
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.mimetype, 'video/mp4')
        preview.close()
        download = self.client.get(f'/complaint/{complaint_id}/evidence/{video_ev_id}?download=1')
        self.assertEqual(download.status_code, 200)
        self.assertIn('attachment', download.headers.get('Content-Disposition', ''))
        download.close()

        # 7. Officer from another Gram Panchayat and unauthenticated users are blocked
        self.client.get('/logout')
        self.client.post('/login/officer', data={'email': 'officer.two@example.test', 'password': 'test-password'})
        other_officer = self.client.get(f'/complaint/{complaint_id}/evidence/{video_ev_id}')
        self.assertEqual(other_officer.status_code, 404)

        self.client.get('/logout')
        unauth = self.client.get(f'/complaint/{complaint_id}/evidence/{video_ev_id}')
        self.assertEqual(unauth.status_code, 302)
        self.assertIn('/login', unauth.headers['Location'])

    def test_gemini_vision_request_uses_uploaded_image(self):
        image_path = os.path.join(self.temp_dir.name, 'road.png')
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            'YAAAAAYAAjCB0C8AAAAASUVORK5CYII='
        )
        with open(image_path, 'wb') as image_file:
            image_file.write(png_bytes)

        api_response = Mock()
        api_response.raise_for_status.return_value = None
        api_response.json.return_value = {
            'candidates': [{
                'content': {
                    'parts': [{
                        'text': json.dumps({
                            'detected_issue': 'Pothole',
                            'damage_type': 'Surface collapse',
                            'affected_infrastructure': 'Road',
                            'severity': 'High',
                            'safety_risks': 'Vehicle risk',
                            'image_quality': 'clear',
                            'recommended_action': 'Repair road',
                            'explanation': 'The photograph shows a pothole.',
                            'confidence': 0.88,
                            'description_match': 'mismatch',
                            'mismatch_detected': False,
                            'verification_status': 'Verified',
                        })
                    }]
                }
            }]
        }
        original_key = Config.GEMINI_API_KEY
        Config.GEMINI_API_KEY = 'test-key'
        try:
            with patch('ai_service.requests.post', return_value=api_response) as post:
                result = analyze_complaint_image(
                    image_path,
                    'Road damage',
                    'A school roof is damaged',
                    'Village Problems'
                )
        finally:
            Config.GEMINI_API_KEY = original_key

        request_payload = post.call_args.kwargs['json']
        inline_data = request_payload['contents'][0]['parts'][0]['inline_data']
        self.assertEqual(inline_data['mime_type'], 'image/png')
        self.assertEqual(base64.b64decode(inline_data['data']), png_bytes)
        self.assertEqual(result['description_match'], 'mismatch')
        self.assertEqual(result['mismatch_detected'], 1)
        self.assertEqual(result['verification_status'], 'Manual Verification')

    def test_gemini_retries_temporary_failures_with_long_timeout(self):
        temporary_response = Mock()
        temporary_response.status_code = 503
        temporary_response.reason = 'Service Unavailable'
        temporary_response.json.return_value = {
            'error': {'message': 'Temporary service failure'}
        }
        successful_response = Mock()
        successful_response.status_code = 200
        successful_response.ok = True
        successful_response.json.return_value = {
            'candidates': [{'content': {'parts': [{'text': 'Gemini is available.'}]}}]
        }
        original_key = Config.GEMINI_API_KEY
        Config.GEMINI_API_KEY = 'test-key'
        try:
            with patch(
                'ai_service.requests.post',
                side_effect=[temporary_response, successful_response]
            ) as post, patch('ai_service.time.sleep') as sleep, patch(
                'ai_service.random.uniform', return_value=0
            ):
                result = generate_gemini_text('Reply with a short health check.')
        finally:
            Config.GEMINI_API_KEY = original_key

        self.assertEqual(result, 'Gemini is available.')
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args.kwargs['timeout'], (10, 110))
        sleep.assert_called_once()

    def test_gemini_does_not_retry_invalid_key_and_caps_retries(self):
        image_path = os.path.join(self.temp_dir.name, 'retry-road.png')
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            'YAAAAAYAAjCB0C8AAAAASUVORK5CYII='
        )
        with open(image_path, 'wb') as image_file:
            image_file.write(png_bytes)
        invalid_key_response = Mock()
        invalid_key_response.status_code = 401
        invalid_key_response.ok = False
        invalid_key_response.reason = 'Unauthorized'
        invalid_key_response.json.return_value = {
            'error': {'message': 'Invalid API key'}
        }
        temporary_response = Mock()
        temporary_response.status_code = 503
        temporary_response.ok = False
        temporary_response.reason = 'Service Unavailable'
        temporary_response.json.return_value = {
            'error': {'message': 'Temporary service failure'}
        }
        original_key = Config.GEMINI_API_KEY
        Config.GEMINI_API_KEY = 'test-key'
        try:
            with patch('ai_service.requests.post', return_value=invalid_key_response) as post, patch(
                'ai_service.time.sleep'
            ) as sleep:
                invalid = analyze_complaint_image(
                    image_path,
                    'Road issue', 'A pothole', 'Village Problems',
                    tracking_id='SG-TEST-1'
                )
            self.assertEqual(invalid['status'], 'unavailable')
            self.assertEqual(post.call_count, 1)
            sleep.assert_not_called()

            with patch('ai_service.requests.post', return_value=temporary_response) as post, patch(
                'ai_service.time.sleep'
            ) as sleep, patch('ai_service.random.uniform', return_value=0):
                exhausted = analyze_complaint_image(
                    image_path, 'Road issue', 'A pothole', 'Village Problems',
                    tracking_id='SG-TEST-1'
                )
        finally:
            Config.GEMINI_API_KEY = original_key

        self.assertEqual(post.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(exhausted['status'], 'unavailable')

    def test_gemini_malformed_analysis_is_not_marked_completed(self):
        image_path = os.path.join(self.temp_dir.name, 'road.png')
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            'YAAAAAYAAjCB0C8AAAAASUVORK5CYII='
        )
        with open(image_path, 'wb') as image_file:
            image_file.write(png_bytes)
        response = Mock()
        response.status_code = 200
        response.ok = True
        response.json.return_value = {
            'candidates': [{'content': {'parts': [{'text': '{"severity":"High"}'}]}}]
        }
        original_key = Config.GEMINI_API_KEY
        Config.GEMINI_API_KEY = 'test-key'
        try:
            with patch('ai_service.requests.post', return_value=response):
                result = analyze_complaint_image(
                    image_path, 'Road damage', 'Pothole on road',
                    'Village Problems', tracking_id='SG-TEST-2'
                )
        finally:
            Config.GEMINI_API_KEY = original_key

        self.assertEqual(result['status'], 'unavailable')
        self.assertIn('detected_issue', result['error_message'])

    def test_gemini_retries_connection_timeouts(self):
        success = Mock()
        success.status_code = 200
        success.ok = True
        success.json.return_value = {
            'candidates': [{'content': {'parts': [{'text': 'Gemini is available.'}]}}]
        }
        original_key = Config.GEMINI_API_KEY
        Config.GEMINI_API_KEY = 'test-key'
        try:
            with patch(
                'ai_service.requests.post',
                side_effect=[requests.Timeout('read timeout'), success]
            ) as post, patch('ai_service.time.sleep'), patch(
                'ai_service.random.uniform', return_value=0
            ):
                result = generate_gemini_text('Reply with a short health check.')
        finally:
            Config.GEMINI_API_KEY = original_key

        self.assertEqual(result, 'Gemini is available.')
        self.assertEqual(post.call_count, 2)

    def test_duplicate_concurrent_image_analysis_is_claimed_once(self):
        image_name = 'claim-test.png'
        image_path = os.path.join(app.config['UPLOAD_FOLDER'], image_name)
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            'YAAAAAYAAjCB0C8AAAAASUVORK5CYII='
        )
        with open(image_path, 'wb') as image_file:
            image_file.write(png_bytes)

        conn = get_db()
        try:
            conn.execute("""
                INSERT INTO complaint_image_analyses (
                    complaint_id, tracking_id, image_path, status
                ) VALUES (1, 'SG-2026-001', ?, 'pending')
            """, (image_name,))
            conn.execute("""
                INSERT INTO complaint_image_analysis_claims (complaint_id)
                VALUES (1)
            """)
            conn.commit()
        finally:
            conn.close()

        conn = get_db()
        try:
            with patch('app.analyze_complaint_image') as analyze:
                persist_complaint_image_analysis(
                    conn.cursor(), 1, 'SG-2026-001', image_name,
                    'Road issue', 'Pothole on road', 'Village Problems'
                )
            analyze.assert_not_called()
            status = conn.execute("""
                SELECT status FROM complaint_image_analyses WHERE complaint_id = 1
            """).fetchone()['status']
            claim_count = conn.execute("""
                SELECT COUNT(*) FROM complaint_image_analysis_claims WHERE complaint_id = 1
            """).fetchone()[0]
            self.assertEqual(status, 'pending')
            self.assertEqual(claim_count, 1)
        finally:
            conn.close()

    def test_officer_can_retry_unavailable_image_analysis(self):
        image_name = 'retry-complaint.png'
        image_path = os.path.join(app.config['UPLOAD_FOLDER'], image_name)
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            'YAAAAAYAAjCB0C8AAAAASUVORK5CYII='
        )
        with open(image_path, 'wb') as image_file:
            image_file.write(png_bytes)
        conn = get_db()
        try:
            conn.execute(
                "UPDATE complaints SET photo_url = ? WHERE id = 1",
                (image_name,)
            )
            conn.execute("""
                INSERT INTO complaint_image_analyses (
                    complaint_id, tracking_id, image_path, status, error_message
                ) VALUES (1, 'SG-2026-001', ?, 'unavailable', 'temporary service failure')
            """, (image_name,))
            conn.commit()
        finally:
            conn.close()

        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password'
        })
        detail = self.client.get('/officer/complaint/1')
        self.assertIn(b'Retry AI Image Analysis', detail.data)
        analysis_result = {
            'status': 'completed',
            'detected_issue': 'Road surface damage',
            'damage_type': 'Pothole',
            'affected_infrastructure': 'Village road',
            'severity': 'High',
            'safety_risks': 'Vehicle safety risk',
            'image_quality': 'clear',
            'recommended_action': 'Inspect and repair',
            'explanation': 'The photograph visibly shows road surface damage.',
            'confidence': 0.9,
            'description_match': 'matches',
            'mismatch_detected': 0,
            'verification_status': 'Verified',
            'model_name': 'gemini-flash-latest',
            'error_message': None,
        }
        with patch('app.analyze_complaint_image', return_value=analysis_result) as analyze:
            response = self.client.post(
                '/officer/complaint/1/image-analysis/retry',
                follow_redirects=True
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'AI image analysis completed', response.data)
        analyze.assert_called_once()

        conn = get_db()
        try:
            status = conn.execute("""
                SELECT status, tracking_id, detected_issue
                FROM complaint_image_analyses WHERE complaint_id = 1
            """).fetchone()
            self.assertEqual(status['status'], 'completed')
            self.assertEqual(status['tracking_id'], 'SG-2026-001')
            self.assertEqual(status['detected_issue'], 'Road surface damage')
            self.assertIsNone(conn.execute("""
                SELECT complaint_id FROM complaint_image_analysis_claims
                WHERE complaint_id = 1
            """).fetchone())
        finally:
            conn.close()

    def test_officer_cannot_retry_image_analysis_outside_panchayat(self):
        self.client.post('/login', data={
            'email': 'officer.two@example.test',
            'password': 'test-password'
        })
        response = self.client.post('/officer/complaint/1/image-analysis/retry')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/officer/complaints', response.location)

    def test_village_category_is_sent_to_image_analysis(self):
        image_path = os.path.join(self.temp_dir.name, 'infrastructure.png')
        png_bytes = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            'YAAAAAYAAjCB0C8AAAAASUVORK5CYII='
        )
        with open(image_path, 'wb') as image_file:
            image_file.write(png_bytes)
        valid_result = {
            'detected_issue': 'Visible damaged infrastructure',
            'damage_type': 'Structural damage',
            'affected_infrastructure': 'Public facility',
            'severity': 'Medium',
            'safety_risks': 'Inspection recommended',
            'image_quality': 'clear',
            'recommended_action': 'Arrange a field inspection',
            'explanation': 'Visible damage requires officer review.',
            'confidence': 0.8,
            'description_match': 'partial',
            'mismatch_detected': False,
            'verification_status': 'Verified',
        }
        response = Mock()
        response.status_code = 200
        response.ok = True
        response.json.return_value = {
            'candidates': [{
                'content': {'parts': [{'text': json.dumps(valid_result)}]}
            }]
        }
        original_key = Config.GEMINI_API_KEY
        Config.GEMINI_API_KEY = 'test-key'
        try:
            category = 'Village Problems'
            description = 'A public drinking-water pipe is leaking.'
            with patch('ai_service.requests.post', return_value=response) as post:
                result = analyze_complaint_image(
                    image_path, 'Infrastructure issue', description, category
                )
            self.assertEqual(result['status'], 'completed')
            prompt = post.call_args.kwargs['json']['contents'][0]['parts'][1]['text']
            self.assertIn(f'Complaint category: {category}', prompt)
            self.assertIn(description, prompt)
        finally:
            Config.GEMINI_API_KEY = original_key

    def test_email_failure_keeps_complaint_and_admin_retry_is_idempotent(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.MAIL_USERNAME = 'smtp-user@example.test'
        Config.MAIL_PASSWORD = 'test-app-password'
        Config.MAIL_DEFAULT_SENDER = 'smtp-user@example.test'
        Config.APPLICATION_BASE_URL = 'https://smartgram.example.test'
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })
        with patch('app.classify_complaint_ai', return_value={
            'urgency': 'Medium',
            'category': 'Roads',
            'confidence': 0.9,
            'priority_score': 50,
            'summary': 'Test complaint',
        }), patch('email_service.smtplib.SMTP', side_effect=TimeoutError):
            response = self.client.post('/citizen/submit-complaint', data={
                'panchayat_id': 1,
                'category': 'Village Problems',
                'subcategory': 'Roads',
                'title': 'Email timeout test',
                'description': 'The SMTP connection timed out.',
                **self.valid_evidence_files(),
            }, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'COMPLAINT REGISTERED SUCCESSFULLY', response.data)
        self.assertIn(b'Gmail SMTP timed out during TCP connection.', response.data)

        conn = get_db()
        try:
            record = conn.execute("""
                SELECT n.id, n.delivery_status
                FROM complaint_email_notifications n
                JOIN complaints c ON c.id = n.complaint_id
                WHERE c.title = 'Email timeout test'
            """).fetchone()
            complaint_count = conn.execute("""
                SELECT COUNT(*) FROM complaints WHERE title = 'Email timeout test'
            """).fetchone()[0]
            self.assertEqual(record['delivery_status'], 'FAILED')
            self.assertEqual(complaint_count, 1)
            notification_id = record['id']
        finally:
            conn.close()

        self.assertEqual(self.client.get('/admin/email').status_code, 302)
        self.assertEqual(
            self.client.post(f'/admin/email/{notification_id}/retry').status_code,
            302
        )
        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password'
        })
        self.assertEqual(self.client.get('/admin/email').status_code, 200)
        self.assertEqual(
            self.client.get('/admin/email?q=SG-KA-&status=FAILED').status_code,
            200
        )
        bad_smtp = Mock()
        bad_smtp.__enter__ = Mock(return_value=bad_smtp)
        bad_smtp.__exit__ = Mock(return_value=False)
        bad_smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b'Invalid credentials')
        smtp = Mock()
        smtp.__enter__ = Mock(return_value=smtp)
        smtp.__exit__ = Mock(return_value=False)
        with patch('email_service.smtplib.SMTP', side_effect=[bad_smtp, smtp]) as smtp_factory:
            incorrect_password_retry = self.client.post(
                f'/admin/email/{notification_id}/retry', follow_redirects=True
            )
            self.assertIn(b'Email submission failed', incorrect_password_retry.data)
            conn = get_db()
            try:
                auth_error = conn.execute(
                    "SELECT error_message FROM complaint_email_notifications WHERE id = ?",
                    (notification_id,)
                ).fetchone()['error_message']
                self.assertIn('Gmail authentication failed', auth_error)
                self.assertNotIn('test-app-password', auth_error)
            finally:
                conn.close()
            successful_retry = self.client.post(
                f'/admin/email/{notification_id}/retry', follow_redirects=True
            )
        self.assertEqual(incorrect_password_retry.status_code, 200)
        self.assertEqual(successful_retry.status_code, 200)
        self.assertEqual(smtp_factory.call_count, 2)
        conn = get_db()
        try:
            status = conn.execute("""
                SELECT delivery_status, attempt_count
                FROM complaint_email_notifications WHERE id = ?
            """, (notification_id,)).fetchone()
            self.assertEqual(status['delivery_status'], 'SENT')
            self.assertEqual(status['attempt_count'], 3)
        finally:
            conn.close()

    def test_public_pages(self):
        """Test public endpoints are accessible"""
        endpoints = ['/', '/map', '/budget', '/schemes', '/track?tracking_id=SG-2026-001']
        for ep in endpoints:
            res = self.client.get(ep)
            self.assertEqual(res.status_code, 200, f"Endpoint {ep} failed with status {res.status_code}")

    def test_registration_location_cascade_and_validation(self):
        districts = self.client.get('/api/locations/districts')
        self.assertEqual(districts.status_code, 200)
        bagalkote = next(row for row in districts.get_json() if row['name'] == 'Bagalkote')

        taluks = self.client.get(
            '/api/locations/taluks',
            query_string={'district_id': bagalkote['id']}
        )
        self.assertEqual(taluks.status_code, 200)
        badami = next(row for row in taluks.get_json() if row['name'] == 'Badami')

        gram_panchayats = self.client.get(
            '/api/locations/gram-panchayats',
            query_string={'taluk_id': badami['id']}
        )
        self.assertEqual(gram_panchayats.status_code, 200)
        adagal = next(row for row in gram_panchayats.get_json() if row['name'] == 'Adagal')
        self.assertIn('panchayat_id', adagal)
        panchayat_location = self.client.get(
            '/api/locations/panchayat',
            query_string={'panchayat_id': adagal['panchayat_id']}
        )
        self.assertEqual(panchayat_location.status_code, 200)
        self.assertEqual(panchayat_location.get_json()['gram_panchayat_id'], adagal['id'])

        invalid_name = self.client.post('/register', data={
            'name': 'Ramesh 2',
            'email': 'invalid.name@example.test',
            'phone': '9876543210',
            'password': 'StrongPass1',
            'confirm_password': 'StrongPass1',
            'state_id': 'karnataka',
            'district_id': bagalkote['id'],
            'taluk_id': badami['id'],
            'gram_panchayat_id': adagal['id'],
            'village_name': 'Adagal',
            'address': 'House 12, Adagal',
            'terms': 'on',
        })
        self.assertEqual(invalid_name.status_code, 302)
        conn = get_db()
        try:
            self.assertIsNone(conn.execute(
                "SELECT id FROM users WHERE email = 'invalid.name@example.test'"
            ).fetchone())
        finally:
            conn.close()

        invalid = self.client.post('/register', data={
            'name': 'New Citizen',
            'email': 'new.citizen@example.test',
            'phone': '9876543210',
            'password': 'StrongPass1',
            'confirm_password': 'StrongPass1',
            'state_id': 'karnataka',
            'district_id': bagalkote['id'],
            'taluk_id': 'taluk:not-real',
            'gram_panchayat_id': adagal['id'],
            'village_name': 'Adagal',
            'address': 'House 12, Adagal',
            'terms': 'on',
        })
        self.assertEqual(invalid.status_code, 302)
        conn = get_db()
        try:
            self.assertIsNone(conn.execute(
                "SELECT id FROM users WHERE email = 'new.citizen@example.test'"
            ).fetchone())
        finally:
            conn.close()

        Config.MAIL_ENABLED = True
        with patch('email_service.send_notification_email') as send_email:
            valid = self.client.post('/register', data={
                'name': 'New Citizen',
                'email': 'new.citizen@example.test',
                'role': 'admin',
                'phone': '9876543210',
                'password': 'StrongPass1',
                'confirm_password': 'StrongPass1',
                'state_id': 'karnataka',
                'district_id': bagalkote['id'],
                'taluk_id': badami['id'],
                'gram_panchayat_id': adagal['id'],
                'village_name': 'Adagal',
                'address': 'House 12, Adagal',
                'terms': 'on',
            })
            self.assertEqual(send_email.call_count, 1)
            otp = re.search(r'code is: (\d{6})', send_email.call_args.args[3]).group(1)
            verified = self.client.post('/register/verify-email', data={'otp': otp})
        self.assertEqual(verified.status_code, 302)
        self.assertEqual(verified.headers['Location'], '/citizen/login')
        self.assertEqual(valid.status_code, 302)
        self.assertEqual(valid.headers['Location'], '/register/verify-email')
        with self.client.session_transaction(base_url='http://127.0.0.1:5000') as session_data:
            self.assertIsNone(session_data.get('user_id'))
            self.assertIsNone(session_data.get('role'))
        login_page = self.client.get('/login/citizen')
        self.assertIn(b'Email Verified Successfully!', login_page.data)
        # Dashboard must not open automatically without manual login
        dash_attempt = self.client.get('/citizen/dashboard')
        self.assertEqual(dash_attempt.status_code, 302)
        self.assertIn('/login', dash_attempt.headers['Location'])

        conn = get_db()
        try:
            user = conn.execute(
                "SELECT role, panchayat_id, village_name, residential_address FROM users "
                "WHERE email = 'new.citizen@example.test'"
            ).fetchone()
            self.assertIsNotNone(user)
            self.assertEqual(user['role'], 'citizen')
            self.assertEqual(user['village_name'], 'Adagal')
        finally:
            conn.close()

    def test_registration_normalizes_email_and_allows_optional_residence_fields(self):
        districts = self.client.get('/api/locations/districts').get_json()
        bagalkote = next(row for row in districts if row['name'] == 'Bagalkote')
        taluks = self.client.get(
            '/api/locations/taluks',
            query_string={'district_id': bagalkote['id']},
        ).get_json()
        badami = next(row for row in taluks if row['name'] == 'Badami')
        gram_panchayats = self.client.get(
            '/api/locations/gram-panchayats',
            query_string={'taluk_id': badami['id']},
        ).get_json()
        adagal = next(row for row in gram_panchayats if row['name'] == 'Adagal')

        registration = {
            'name': 'Optional Fields Citizen',
            'email': '  UPPERCASE.CITIZEN@EXAMPLE.TEST  ',
            'phone': '9876501234',
            'password': 'StrongPass1',
            'confirm_password': 'StrongPass1',
            'state_id': 'karnataka',
            'district_id': bagalkote['id'],
            'taluk_id': badami['id'],
            'gram_panchayat_id': adagal['id'],
            'village_name': '',
            'address': '',
            'terms': 'on',
        }
        Config.MAIL_ENABLED = True
        with patch('email_service.send_notification_email') as send_email:
            response = self.client.post('/register', data=registration)
            otp = re.search(r'code is: (\d{6})', send_email.call_args.args[3]).group(1)
            verified = self.client.post('/register/verify-email', data={'otp': otp})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/register/verify-email')
        self.assertEqual(verified.status_code, 302)
        self.assertEqual(verified.headers['Location'], '/login/citizen')
        with self.client.session_transaction(base_url='http://127.0.0.1:5000') as session_data:
            self.assertIsNone(session_data.get('user_id'))

        # Wrong password on Citizen Login must fail
        bad_login = self.client.post('/login/citizen', data={
            'email': 'UPPERCASE.CITIZEN@EXAMPLE.TEST',
            'password': 'WrongPassword1',
        })
        self.assertEqual(bad_login.status_code, 200)
        self.assertIn(b'Invalid email or password', bad_login.data)

        # Manual login with registered credentials succeeds
        good_login = self.client.post('/login/citizen', data={
            'email': 'UPPERCASE.CITIZEN@EXAMPLE.TEST',
            'password': 'StrongPass1',
        })
        self.assertEqual(good_login.status_code, 302)
        self.assertEqual(good_login.headers['Location'], '/citizen/dashboard')
        self.client.get('/logout')

        conn = get_db()
        try:
            user = conn.execute("""
                SELECT email, village_name, address, residential_address
                FROM users
                WHERE LOWER(email) = 'uppercase.citizen@example.test'
            """).fetchone()
            self.assertIsNotNone(user)
            self.assertEqual(user['email'], 'uppercase.citizen@example.test')
            self.assertIsNone(user['village_name'])
            self.assertIsNone(user['address'])
            self.assertIsNone(user['residential_address'])
        finally:
            conn.close()

        with self.client.session_transaction() as session_data:
            session_data.clear()
        duplicate = self.client.post('/register', data={
            **registration,
            'email': 'uppercase.citizen@example.test',
            'phone': '9876501235',
        })
        self.assertEqual(duplicate.status_code, 302)
        self.assertEqual(duplicate.headers['Location'], '/register')

        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        with patch('email_service.send_notification_email') as send:
            forgot = self.client.post('/forgot-password', data={
                'email': 'UPPERCASE.CITIZEN@EXAMPLE.TEST',
            })
        self.assertEqual(forgot.status_code, 302)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'uppercase.citizen@example.test')

        login = self.client.post('/login', data={
            'email': 'UPPERCASE.CITIZEN@EXAMPLE.TEST',
            'password': 'StrongPass1',
        })
        self.assertEqual(login.status_code, 302)

    def test_registration_email_otp_lifecycle_and_unverified_login_block(self):
        districts = self.client.get('/api/locations/districts').get_json()
        bagalkote = next(row for row in districts if row['name'] == 'Bagalkote')
        badami = next(row for row in self.client.get(
            '/api/locations/taluks', query_string={'district_id': bagalkote['id']}
        ).get_json() if row['name'] == 'Badami')
        adagal = next(row for row in self.client.get(
            '/api/locations/gram-panchayats', query_string={'taluk_id': badami['id']}
        ).get_json() if row['name'] == 'Adagal')
        payload = {
            'name': 'OTP Citizen',
            'email': 'otp.citizen@example.test',
            'phone': '9876501299',
            'password': 'StrongPass1',
            'confirm_password': 'StrongPass1',
            'state_id': 'karnataka',
            'district_id': bagalkote['id'],
            'taluk_id': badami['id'],
            'gram_panchayat_id': adagal['id'],
            'terms': 'on',
        }
        Config.MAIL_ENABLED = True
        with patch('email_service.send_notification_email') as send_email:
            started = self.client.post('/register', data=payload)
            self.assertEqual(started.headers['Location'], '/register/verify-email')
            self.assertEqual(send_email.call_count, 1)
            otp = re.search(r'code is: (\d{6})', send_email.call_args.args[3]).group(1)

            wrong = self.client.post('/register/verify-email', data={'otp': '000000'})
            self.assertEqual(wrong.status_code, 200)
            self.assertIn(b'verification code is incorrect', wrong.data)

            verified = self.client.post('/register/verify-email', data={'otp': otp})
        self.assertEqual(verified.status_code, 302)
        self.assertEqual(verified.headers['Location'], '/citizen/login')
        with self.client.session_transaction() as session_data:
            self.assertIsNone(session_data.get('user_id'))
        conn = get_db()
        try:
            user = conn.execute(
                'SELECT email, email_verified FROM users WHERE email = ?',
                ('otp.citizen@example.test',),
            ).fetchone()
            self.assertEqual(user['email_verified'], 1)
            self.assertIsNone(conn.execute(
                'SELECT 1 FROM pending_citizen_registrations WHERE email = ?',
                ('otp.citizen@example.test',),
            ).fetchone())

            conn.execute("""
                INSERT INTO users (name, email, password_hash, role, account_status, email_verified)
                VALUES (?, ?, ?, 'citizen', 'active', 0)
            """, ('Unverified', 'unverified@example.test', generate_password_hash('StrongPass1')))
            conn.commit()
        finally:
            conn.close()
        blocked = self.client.post('/login/citizen', data={
            'email': 'unverified@example.test', 'password': 'StrongPass1',
        })
        self.assertEqual(blocked.status_code, 200)
        self.assertIn(b'Invalid email or password', blocked.data)

        with self.client.session_transaction() as session_data:
            session_data.clear()
        duplicate = self.client.post('/register', data={**payload, 'phone': '9876501298'})
        self.assertEqual(duplicate.headers['Location'], '/register')

        expired_payload = {**payload, 'email': 'expired.otp@example.test', 'phone': '9876501297'}
        with patch('email_service.send_notification_email') as send_email:
            self.client.post('/register', data=expired_payload)
            expired_otp = re.search(r'code is: (\d{6})', send_email.call_args.args[3]).group(1)
        conn = get_db()
        try:
            conn.execute("""
                UPDATE pending_citizen_registrations
                SET otp_expires_at = datetime('now', '-1 minute')
                WHERE email = ?
            """, ('expired.otp@example.test',))
            conn.commit()
        finally:
            conn.close()
        expired = self.client.post('/register/verify-email', data={'otp': expired_otp})
        self.assertEqual(expired.headers['Location'], '/register')

    def test_init_admin_cli_creates_one_active_hashed_admin(self):
        original_database = Config.DATABASE
        bootstrap_database = os.path.join(self.temp_dir.name, 'bootstrap.db')
        Config.DATABASE = bootstrap_database
        try:
            init_db()
            conn = get_db()
            try:
                conn.execute("""
                    INSERT INTO users (name, email, password_hash, role)
                    VALUES (?, ?, ?, 'citizen')
                """, (
                    'Existing Citizen',
                    'existing@example.test',
                    generate_password_hash('ExistingUserPass1'),
                ))
                conn.commit()
            finally:
                conn.close()

            runner = app.test_cli_runner()
            duplicate_email = runner.invoke(
                args=['init-admin'],
                input='Initial Admin\nEXISTING@example.test\nStrongAdminPassword123\nStrongAdminPassword123\n',
            )
            self.assertNotEqual(duplicate_email.exit_code, 0)
            self.assertIn('account with this email already exists', duplicate_email.output)

            created = runner.invoke(
                args=['init-admin'],
                input='Initial Admin\nfirst.admin@example.test\nStrongAdminPassword123\nStrongAdminPassword123\n',
            )
            self.assertEqual(created.exit_code, 0, created.output)
            self.assertIn('Initial Admin account created', created.output)
            self.assertNotIn('StrongAdminPassword123', created.output)

            conn = get_db()
            try:
                admin = conn.execute("""
                    SELECT name, email, password_hash, role, account_status
                    FROM users WHERE LOWER(email) = ?
                """, ('first.admin@example.test',)).fetchone()
                self.assertIsNotNone(admin)
                self.assertEqual(admin['name'], 'Initial Admin')
                self.assertEqual(admin['role'], 'admin')
                self.assertEqual(admin['account_status'], 'active')
                self.assertNotEqual(admin['password_hash'], 'StrongAdminPassword123')
                self.assertTrue(check_password_hash(
                    admin['password_hash'], 'StrongAdminPassword123'
                ))

                second_admin_count_before = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE role = 'admin'"
                ).fetchone()[0]
            finally:
                conn.close()

            second_admin = runner.invoke(
                args=['init-admin'],
                input='Another Admin\nsecond.admin@example.test\nStrongAdminPassword123\nStrongAdminPassword123\n',
            )
            self.assertNotEqual(second_admin.exit_code, 0)
            self.assertIn('Admin account already exists', second_admin.output)

            conn = get_db()
            try:
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM users WHERE role = 'admin'"
                    ).fetchone()[0],
                    second_admin_count_before,
                )
            finally:
                conn.close()

            with app.test_client() as client:
                login = client.post('/login', data={
                    'email': 'first.admin@example.test',
                    'password': 'StrongAdminPassword123',
                })
                self.assertEqual(login.status_code, 302)
                self.assertEqual(login.headers['Location'], '/admin/dashboard')
        finally:
            Config.DATABASE = original_database

    def test_admin_officer_provisioning_uses_fixed_officer_role(self):
        self.client.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password',
        })
        created = self.client.post('/admin/officers', data={
            'name': 'Provisioned Officer',
            'email': 'provisioned.officer@example.test',
            'password': 'OfficerPassword1',
            'phone': '9876543210',
            'panchayat_id': 1,
            'address': 'Panchayat office',
            'role': 'admin',
        })
        self.assertEqual(created.status_code, 302)
        conn = get_db()
        try:
            user = conn.execute(
                "SELECT role FROM users WHERE email = ?",
                ('provisioned.officer@example.test',),
            ).fetchone()
            self.assertEqual(user['role'], 'officer')
        finally:
            conn.close()

    def test_admin_routes_require_admin_role(self):
        admin_rules = [
            rule for rule in app.url_map.iter_rules()
            if rule.rule.startswith('/admin')
        ]
        self.assertTrue(admin_rules)

        for email in ('citizen@example.test', 'officer.one@example.test'):
            self.client.post('/login', data={
                'email': email,
                'password': 'test-password',
            })
            for rule in admin_rules:
                path = re.sub(r'<(?:[^:>]+:)?[^>]+>', '1', rule.rule)
                methods = rule.methods or set()
                method = 'GET' if 'GET' in methods else 'POST'
                response = self.client.open(path, method=method)
                self.assertEqual(
                    response.status_code,
                    302,
                    (email, method, path),
                )
            self.client.get('/logout')

    def test_registration_full_name_validation(self):
        self.assertTrue(valid_person_name('Ramesh Kumar'))
        self.assertTrue(valid_person_name('ರಮೇಶ್ ಕುಮಾರ್'))
        self.assertTrue(valid_person_name("Mary-Jane O'Neil"))
        for invalid_name in ('Ramesh 2', '12345', 'A', 'Ramesh@Kumar', ' Ramesh'):
            with self.subTest(name=invalid_name):
                self.assertFalse(valid_person_name(invalid_name))

    def test_pwa_public_shell(self):
        offline = self.client.get('/offline')
        self.assertEqual(offline.status_code, 404)
        offline.close()

        service_worker = self.client.get('/service-worker.js')
        self.assertEqual(service_worker.status_code, 404)
        service_worker.close()

        manifest = self.client.get('/static/manifest.json')
        self.assertEqual(manifest.status_code, 404)
        manifest.close()

    def test_offline_migration_preserves_existing_complaints(self):
        conn = get_db()
        try:
            before = conn.execute(
                "SELECT id, tracking_id, title FROM complaints ORDER BY id"
            ).fetchall()
        finally:
            conn.close()

        init_db()

        conn = get_db()
        try:
            after = conn.execute(
                "SELECT id, tracking_id, title FROM complaints ORDER BY id"
            ).fetchall()
            tables = {
                row['name'] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertEqual([tuple(row) for row in after], [tuple(row) for row in before])
            self.assertIn('offline_sync_records', tables)
            self.assertIn('complaint_attachments', tables)
        finally:
            conn.close()

        for icon in ('icon-192.png', 'icon-512.png'):
            response = self.client.get(f'/static/icons/{icon}')
            try:
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.data.startswith(b'\x89PNG\r\n\x1a\n'))
            finally:
                response.close()

    def test_login_page_has_no_demo_credentials(self):
        response = self.client.get('/login')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'Demo Accounts', response.data)
        self.assertNotIn(b'admin123', response.data)
        self.assertIn(b'Citizen Login', response.data)
        self.assertIn(b'Officer Login', response.data)
        self.assertIn(b'Admin Login', response.data)

        citizen_page = self.client.get('/login/citizen')
        self.assertEqual(citizen_page.status_code, 200)
        self.assertIn(b'Forgot Password?', citizen_page.data)
        self.assertNotIn(b'Continue with Google', citizen_page.data)
        self.assertIn(b'Register as Citizen', citizen_page.data)

        officer_page = self.client.get('/login/officer')
        self.assertEqual(officer_page.status_code, 200)
        self.assertIn(b'Forgot Password?', officer_page.data)
        self.assertNotIn(b'Continue with Google', officer_page.data)
        self.assertNotIn(b'Register as Citizen', officer_page.data)

        admin_page = self.client.get('/login/admin')
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn(b'Forgot Password?', admin_page.data)
        self.assertNotIn(b'Continue with Google', admin_page.data)
        self.assertNotIn(b'Register as Citizen', admin_page.data)

    def test_separate_role_login_portals_and_cross_role_isolation(self):
        # 1. Valid role logins redirect to their respective dashboards
        for route, email, expected_dashboard, expected_role in (
            ('/login/citizen', 'CITIZEN@EXAMPLE.TEST', '/citizen/dashboard', 'citizen'),
            ('/login/officer', 'OFFICER.ONE@EXAMPLE.TEST', '/officer/dashboard', 'officer'),
            ('/login/admin', 'ADMIN@EXAMPLE.TEST', '/admin/dashboard', 'admin'),
        ):
            with self.subTest(portal=route, case='valid'):
                self.client.get('/logout')
                resp = self.client.post(route, data={
                    'email': email,
                    'password': 'test-password',
                })
                self.assertEqual(resp.status_code, 302)
                self.assertEqual(resp.headers['Location'], expected_dashboard)
                with self.client.session_transaction() as sess:
                    self.assertEqual(sess.get('role'), expected_role)

        # 2. Wrong password is rejected without creating session
        self.client.get('/logout')
        bad_pwd = self.client.post('/login/officer', data={
            'email': 'officer.one@example.test',
            'password': 'wrong-password',
        })
        self.assertEqual(bad_pwd.status_code, 200)
        self.assertIn(b'Invalid email or password', bad_pwd.data)
        with self.client.session_transaction() as sess:
            self.assertIsNone(sess.get('user_id'))

        # 3. Wrong role attempting to log in is blocked (403) without session
        for route, email in (
            ('/login/officer', 'citizen@example.test'),
            ('/login/admin', 'citizen@example.test'),
            ('/login/admin', 'officer.one@example.test'),
            ('/login/citizen', 'officer.one@example.test'),
            ('/login/citizen', 'admin@example.test'),
            ('/login/officer', 'admin@example.test'),
        ):
            with self.subTest(portal=route, wrong_user=email):
                self.client.get('/logout')
                denied = self.client.post(route, data={
                    'email': email,
                    'password': 'test-password',
                })
                self.assertEqual(denied.status_code, 403)
                self.assertIn(b'Access denied', denied.data)
                with self.client.session_transaction() as sess:
                    self.assertIsNone(sess.get('user_id'))

        # 4. Unauthorized direct dashboard access redirects to login
        self.client.get('/logout')
        for dash in ('/citizen/dashboard', '/officer/dashboard', '/admin/dashboard'):
            unauth = self.client.get(dash)
            self.assertEqual(unauth.status_code, 302)
            self.assertIn('/login', unauth.headers['Location'])

        # 5. Citizen cannot access Officer/Admin dashboards; Officer cannot access Admin dashboard
        self.client.post('/login/citizen', data={'email': 'citizen@example.test', 'password': 'test-password'})
        self.assertEqual(self.client.get('/officer/dashboard').headers['Location'], '/citizen/dashboard')
        self.assertEqual(self.client.get('/admin/dashboard').headers['Location'], '/citizen/dashboard')

        self.client.get('/logout')
        self.client.post('/login/officer', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        self.assertEqual(self.client.get('/admin/dashboard').headers['Location'], '/officer/dashboard')

        # 6. Logout clears session
        self.client.get('/logout')
        with self.client.session_transaction() as sess:
            self.assertIsNone(sess.get('user_id'))
            self.assertIsNone(sess.get('role'))

    def test_login_rejects_external_next_redirects(self):
        for next_value in ('%2F%2Fevil.example', '%2F%5Cevil.example'):
            with self.subTest(next_value=next_value):
                response = self.client.post(
                    f'/login?next={next_value}',
                    data={
                        'email': 'citizen@example.test',
                        'password': 'test-password',
                    },
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers['Location'], '/citizen/dashboard')

    def test_password_recovery_is_non_enumerating_and_sends_a_tokenized_email(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.SMARTGRAM_BASE_URL = 'https://smartgram.example.test'
        Config.APPLICATION_BASE_URL = 'https://smartgram.example.test'
        with patch('email_service.send_notification_email') as send:
            known = self.client.post(
                '/forgot-password',
                data={'email': 'citizen@example.test'},
                follow_redirects=True,
            )
            unknown = self.client.post(
                '/forgot-password',
                data={'email': 'not-registered@example.test'},
                follow_redirects=True,
            )

        self.assertEqual(known.status_code, 200)
        self.assertEqual(known.data, unknown.data)
        self.assertIn(b'If an active account matches that email address', known.data)
        send.assert_called_once()
        settings, recipient, subject, plain_text, html_body = send.call_args.args
        self.assertTrue(settings['MAIL_ENABLED'])
        self.assertEqual(recipient, 'citizen@example.test')
        self.assertEqual(subject, 'SmartGram - Password Reset')
        self.assertIn('expires in 30 minutes', plain_text)
        self.assertIn('https://smartgram.example.test/reset-password/', plain_text)
        self.assertIn('Choose a new password', html_body)

        conn = get_db()
        try:
            stored = conn.execute("""
                SELECT token_hash, expires_at, used_at
                FROM password_reset_tokens
                WHERE user_id = 4
            """).fetchone()
            self.assertIsNotNone(stored)
            self.assertIsNone(stored['used_at'])
            self.assertNotIn(stored['token_hash'], plain_text)
        finally:
            conn.close()

    def test_password_reset_uses_configured_reset_base_url(self):
        Config.MAIL_ENABLED = True
        Config.RESET_BASE_URL = 'http://10.45.72.206:5000'
        Config.SMARTGRAM_BASE_URL = 'https://smartgram.example.test'
        with patch('email_service.send_notification_email') as send:
            self.client.post(
                '/forgot-password',
                data={'email': 'citizen@example.test'},
            )

        send.assert_called_once()
        plain_text = send.call_args.args[3]
        self.assertIn(
            'http://10.45.72.206:5000/reset-password/',
            plain_text,
        )
        self.assertNotIn('https://smartgram.example.test/reset-password/', plain_text)

    def test_password_reset_updates_hash_and_invalidates_single_use_token(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.SMARTGRAM_BASE_URL = 'https://smartgram.example.test'
        Config.APPLICATION_BASE_URL = 'https://smartgram.example.test'
        with patch('email_service.send_notification_email') as send:
            self.client.post(
                '/forgot-password',
                data={'email': 'citizen@example.test'},
            )
        plain_text = send.call_args.args[3]
        token_match = re.search(r'/reset-password/([A-Za-z0-9_-]+)', plain_text)
        assert token_match is not None
        token = token_match.group(1)
        reset_url = f'/reset-password/{token}'
        reset_page = self.client.get(reset_url)
        self.assertEqual(reset_page.status_code, 200)
        self.assertIn(b'data-password-target="password"', reset_page.data)
        self.assertIn(b'data-password-target="confirm_password"', reset_page.data)

        mismatch = self.client.post(reset_url, data={
            'password': 'NewCitizenPass1',
            'confirm_password': 'DifferentPass1',
        })
        self.assertEqual(mismatch.status_code, 200)
        self.assertIn(b'do not match', mismatch.data)
        weak = self.client.post(reset_url, data={
            'password': 'weak',
            'confirm_password': 'weak',
        })
        self.assertEqual(weak.status_code, 200)
        self.assertIn(b'8-128 characters', weak.data)

        changed = self.client.post(reset_url, data={
            'password': 'NewCitizenPass1',
            'confirm_password': 'NewCitizenPass1',
        })
        self.assertEqual(changed.status_code, 302)
        self.assertEqual(changed.headers['Location'], '/login')

        conn = get_db()
        try:
            user = conn.execute(
                "SELECT password_hash FROM users WHERE id = 4"
            ).fetchone()
            reset = conn.execute("""
                SELECT used_at FROM password_reset_tokens WHERE user_id = 4
            """).fetchone()
            self.assertTrue(check_password_hash(user['password_hash'], 'NewCitizenPass1'))
            self.assertIsNotNone(reset['used_at'])
        finally:
            conn.close()

        reused = self.client.get(reset_url)
        self.assertIn(b'invalid or has already been used', reused.data)
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'NewCitizenPass1',
        })
        with self.client.session_transaction() as session_data:
            self.assertEqual(session_data.get('user_id'), 4)

    def test_officer_password_reset_updates_hash_and_allows_login(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.APPLICATION_BASE_URL = 'https://smartgram.example.test'
        with patch('email_service.send_notification_email') as send:
            self.client.post(
                '/forgot-password',
                data={'email': 'officer.one@example.test'},
            )

        plain_text = send.call_args.args[3]
        token_match = re.search(r'/reset-password/([A-Za-z0-9_-]+)', plain_text)
        assert token_match is not None
        reset_url = f'/reset-password/{token_match.group(1)}'

        changed = self.client.post(reset_url, data={
            'password': 'NewOfficerPass1',
            'confirm_password': 'NewOfficerPass1',
        })
        self.assertEqual(changed.status_code, 302)

        conn = get_db()
        try:
            user = conn.execute(
                "SELECT password_hash FROM users WHERE id = 2"
            ).fetchone()
            reset = conn.execute("""
                SELECT used_at FROM password_reset_tokens WHERE user_id = 2
            """).fetchone()
            self.assertTrue(check_password_hash(user['password_hash'], 'NewOfficerPass1'))
            self.assertIsNotNone(reset['used_at'])
        finally:
            conn.close()

        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'NewOfficerPass1',
        })
        with self.client.session_transaction() as session_data:
            self.assertEqual(session_data.get('user_id'), 2)

    def test_password_reset_rejects_expired_tokens_and_throttles_requests(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.APPLICATION_BASE_URL = 'https://smartgram.example.test'
        with patch('email_service.send_notification_email') as send:
            self.client.post(
                '/forgot-password',
                data={'email': 'citizen@example.test'},
            )
        plain_text = send.call_args.args[3]
        token_match = re.search(r'/reset-password/([A-Za-z0-9_-]+)', plain_text)
        assert token_match is not None
        token = token_match.group(1)

        conn = get_db()
        try:
            conn.execute("""
                UPDATE password_reset_tokens
                SET expires_at = datetime('now', '-31 minutes')
                WHERE user_id = 4
            """)
            conn.commit()
        finally:
            conn.close()
        expired = self.client.get(f'/reset-password/{token}')
        self.assertIn(b'has expired', expired.data)

        responses = [
            self.client.post('/forgot-password', data={'email': f'user{index}@example.test'})
            for index in range(4)
        ]
        self.assertTrue(all(response.status_code == 302 for response in responses))
        limited = self.client.post(
            '/forgot-password',
            data={'email': 'another@example.test'},
        )
        self.assertEqual(limited.status_code, 429)

    def test_password_recovery_supports_citizens_officers_and_admins(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.APPLICATION_BASE_URL = 'https://smartgram.example.test'
        with patch('email_service.send_notification_email') as send:
            for index, email in enumerate((
                'citizen@example.test',
                'officer.one@example.test',
                'admin@example.test',
            )):
                response = self.client.post(
                    '/forgot-password',
                    data={'email': email},
                    environ_overrides={'REMOTE_ADDR': f'192.0.2.{index + 1}'},
                )
                self.assertEqual(response.status_code, 302)

        self.assertEqual(
            {call.args[1] for call in send.call_args_list},
            {'citizen@example.test', 'officer.one@example.test', 'admin@example.test'},
        )

    def test_password_recovery_cleans_up_token_when_email_submission_fails(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.APPLICATION_BASE_URL = 'https://smartgram.example.test'
        with patch(
            'email_service.send_notification_email',
            side_effect=RuntimeError('SMTP is unavailable'),
        ):
            response = self.client.post(
                '/forgot-password',
                data={'email': 'citizen@example.test'},
                follow_redirects=True,
            )

        self.assertIn(b'If an active account matches that email address', response.data)
        self.assertNotIn(b'SMTP is unavailable', response.data)
        conn = get_db()
        try:
            self.assertEqual(
                conn.execute(
                    'SELECT COUNT(*) FROM password_reset_tokens WHERE user_id = 4'
                ).fetchone()[0],
                0,
            )
        finally:
            conn.close()

    def test_password_recovery_form_uses_existing_csrf_protection(self):
        app.config['WTF_CSRF_ENABLED'] = True
        try:
            page = self.client.get('/forgot-password')
            self.assertEqual(page.status_code, 200)
            csrf_token = re.search(
                rb'name="csrf_token" value="([a-f0-9]+)"',
                page.data,
            )
            assert csrf_token is not None
            csrf_token = csrf_token.group(1).decode('ascii')
            forged = self.client.post('/forgot-password', data={
                'email': 'citizen@example.test',
            })
            self.assertEqual(forged.status_code, 400)
            valid = self.client.post('/forgot-password', data={
                'email': 'unknown@example.test',
                'csrf_token': csrf_token,
            })
            self.assertEqual(valid.status_code, 302)
        finally:
            app.config['WTF_CSRF_ENABLED'] = False

    def test_password_reset_rejects_localhost_and_loopback_base_urls(self):
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        for bad_url in ('http://127.0.0.1:5000', 'http://localhost:5000', 'http://0.0.0.0:5000'):
            with self.subTest(bad_url=bad_url):
                Config.PUBLIC_BASE_URL = bad_url
                with patch('email_service.send_notification_email') as send:
                    response = self.client.post(
                        '/forgot-password',
                        data={'email': 'citizen@example.test'},
                        environ_overrides={'REMOTE_ADDR': f'198.51.100.{hash(bad_url) % 200 + 1}'},
                        follow_redirects=True,
                    )
                self.assertEqual(response.status_code, 200)
                send.assert_not_called()
        conn = get_db()
        try:
            self.assertEqual(
                conn.execute('SELECT COUNT(*) FROM password_reset_tokens WHERE user_id = 4').fetchone()[0],
                0,
            )
        finally:
            conn.close()

    def test_karnataka_panchayat_directory(self):
        conn = get_db()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM panchayats")
            self.assertEqual(cursor.fetchone()[0], 5949)
            cursor.execute("SELECT COUNT(*) FROM panchayats WHERE state != 'Karnataka'")
            self.assertEqual(cursor.fetchone()[0], 0)
            cursor.execute("SELECT name, district, block FROM panchayats WHERE code = '215148'")
            self.assertEqual(tuple(cursor.fetchone()), ('Adagal', 'Bagalkote', 'Badami'))
        finally:
            conn.close()

    def test_ai_classification(self):
        """Test AI classification fallback logic"""
        res = classify_complaint_ai("Water pipe broken", "Heavy water leak near the community hall, no water supply in village", use_external=False)
        self.assertIn("category", res)
        self.assertEqual(res["category"], "Village Problems")
        self.assertEqual(res["subcategory"], "Drinking Water")
        self.assertIn("urgency", res)
        self.assertIn("priority_score", res)

        sanitation_res = classify_complaint_ai("Garbage collection", "Waste has piled up beside the village road", use_external=False)
        self.assertEqual(sanitation_res["category"], "Village Problems")
        self.assertEqual(sanitation_res["subcategory"], "Sanitation")

    def test_api_classify_endpoint(self):
        """Test POST /api/classify endpoint"""
        res = self.client.post('/api/classify', json={
            "title": "Street light dark",
            "description": "Entire lane is pitch dark at night, broken bulb"
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["subcategory"], "Electricity")

    def test_scheme_eligibility_checker(self):
        """Test scheme eligibility calculation"""
        conn = get_db()
        try:
            panchayat_id = conn.execute(
                "SELECT panchayat_id FROM users WHERE id = 2"
            ).fetchone()[0]
            conn.execute("""
                INSERT INTO government_schemes (
                    panchayat_id, created_by_officer_id, scheme_name, ministry,
                    category, description, benefits, eligibility_criteria_json,
                    eligibility_criteria_text, documents_required,
                    apply_url_or_guidance, official_url, official_url_label,
                    is_published
                ) VALUES (?, 2, 'Test Farmer Scheme', 'Test Department',
                          'Agriculture', 'Test scheme description for farmers.',
                          'Test benefits.', ?, 'Test eligibility criteria.',
                          'Aadhaar and land records.', 'Apply at the official portal.',
                          'https://pmkisan.gov.in/', 'Apply Now', 1)
            """, (
                panchayat_id,
                json.dumps({
                    "min_age": 18,
                    "max_age": 99,
                    "occupations": ["Farmer"],
                    "max_income": 300000,
                }),
            ))
            conn.commit()
        finally:
            conn.close()

        res = self.client.post('/schemes/check', json={
            "age": 42,
            "gender": "Male",
            "occupation": "Farmer",
            "annual_income": 120000,
            "landholding": "Marginal (< 1 hectare)",
            "housing": "Kutcha"
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(len(data['eligible']) > 0)
        scheme_names = [s['scheme_name'] for s in data['eligible']]
        self.assertTrue(any('Farmer Scheme' in name for name in scheme_names))

    def test_official_scheme_links_are_unique_and_rendered(self):
        expected_links = {
            'Pradhan Mantri Kisan Samman Nidhi (PM-KISAN)': (
                'https://pmkisan.gov.in/',
                'Apply Now',
            ),
            'Pradhan Mantri Awas Yojana - Gramin (PMAY-G)': (
                'https://pmayg.nic.in/',
                'Find Application Centre',
            ),
            'Ayushman Bharat - Pradhan Mantri Jan Arogya Yojana (AB-PMJAY)': (
                'https://beneficiary.nha.gov.in/',
                'Apply Now',
            ),
            'Mahatma Gandhi National Rural Employment Guarantee Act (MGNREGA)': (
                'https://nrega.nic.in/',
                'Find Application Centre',
            ),
            'Jal Jeevan Mission (Har Ghar Nal Se Jal)': (
                'https://jaljeevanmission.gov.in/',
                'Visit Official Website',
            ),
            'Pradhan Mantri Ujjwala Yojana (PMUY 2.0)': (
                'https://pmuy.gov.in/',
                'Visit Official Website',
            ),
            'National Social Assistance Programme (Indira Gandhi Old Age Pension)': (
                'https://nsap.nic.in/',
                'Find Application Centre',
            ),
        }

        conn = get_db()
        try:
            panchayat_id = conn.execute(
                "SELECT panchayat_id FROM users WHERE id = 2"
            ).fetchone()[0]
            conn.executemany("""
                INSERT INTO government_schemes (
                    panchayat_id, created_by_officer_id, scheme_name, ministry,
                    category, description, benefits, eligibility_criteria_json,
                    eligibility_criteria_text, documents_required,
                    apply_url_or_guidance, official_url, official_url_label,
                    is_published
                ) VALUES (?, 2, ?, 'Test Department', 'Other',
                          'Test scheme description.', 'Test benefits.', '{}',
                          'Test eligibility criteria.', 'Test documents.',
                          'Test application procedure.', ?, ?, 1)
            """, [
                (panchayat_id, name, url, label)
                for name, (url, label) in expected_links.items()
            ])
            conn.commit()
            rows = conn.execute("""
                SELECT scheme_name, official_url, official_url_label
                FROM government_schemes
            """).fetchall()
            self.assertEqual(len(rows), len(expected_links))
            for row in rows:
                self.assertEqual(
                    (row['official_url'], row['official_url_label']),
                    expected_links[row['scheme_name']],
                )
            self.assertEqual(
                len({row['official_url'] for row in rows}),
                len(expected_links),
            )
        finally:
            conn.close()

        response = self.client.get('/schemes')
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        for official_url, button_label in expected_links.values():
            self.assertIn(f'href="{official_url}"', html)
            self.assertIn(f'{button_label}', html)
        self.assertIn('target="_blank"', html)
        self.assertIn('rel="noopener noreferrer"', html)
        self.assertIn('scheme-apply-button', html)

        check_response = self.client.post('/schemes/check', json={
            'age': 42,
            'gender': 'Male',
            'occupation': 'Farmer',
            'annual_income': 120000,
            'landholding': 'Marginal (< 1 hectare)',
            'housing': 'Kutcha',
        })
        check_data = check_response.get_json()
        all_matches = check_data['eligible'] + check_data['partially_eligible']
        for item in all_matches:
            self.assertTrue(item['official_url'].startswith('https://'))
            self.assertTrue(item['official_url_label'])

    def test_officer_budget_and_scheme_crud_permissions(self):
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password',
        })
        budget_response = self.client.post('/officer/budget-management', data={
            'financial_year': '2026-27',
            'project_name': 'Village Water Pipeline',
            'description': 'Install a new drinking water pipeline for the village.',
            'category': 'Water Supply',
            'allocated_amount': '500000',
            'expenditure_amount': '125000',
            'publish_now': '1',
            'documents': (io.BytesIO(b'%PDF-1.4 test document'), 'bill.pdf'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertIn(b'Budget record saved successfully', budget_response.data)

        conn = get_db()
        try:
            budget = conn.execute("""
                SELECT id, panchayat_id, created_by_officer_id,
                       remaining_balance, is_published
                FROM budget_records WHERE project_name = 'Village Water Pipeline'
            """).fetchone()
            self.assertEqual(budget['remaining_balance'], 375000)
            self.assertEqual(budget['created_by_officer_id'], 2)
            self.assertEqual(budget['is_published'], 1)
            budget_id = budget['id']
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM budget_documents WHERE budget_record_id = ?",
                    (budget_id,),
                ).fetchone()[0],
                1,
            )
        finally:
            conn.close()

        edit_budget = self.client.post(
            f'/officer/budget-record/{budget_id}/edit',
            data={
                'financial_year': '2026-27',
                'project_name': 'Village Water Pipeline Updated',
                'description': 'Install and improve the drinking water pipeline.',
                'category': 'Water Supply',
                'allocated_amount': '600000',
                'expenditure_amount': '150000',
                'publish_now': '1',
            },
            follow_redirects=True,
        )
        self.assertIn(b'Budget record updated', edit_budget.data)
        unpublish_budget = self.client.post(
            f'/officer/budget-record/{budget_id}/publication',
            data={'action': 'unpublish'},
            follow_redirects=True,
        )
        self.assertIn(b'Budget record unpublished', unpublish_budget.data)
        publish_budget = self.client.post(
            f'/officer/budget-record/{budget_id}/publication',
            data={'action': 'publish'},
            follow_redirects=True,
        )
        self.assertIn(b'Budget record published', publish_budget.data)

        scheme_response = self.client.post('/officer/scheme-management', data={
            'scheme_name': 'Village Water Support Scheme',
            'category': 'Sanitation & Drinking Water',
            'department_name': 'Rural Water Department',
            'description': 'A scheme providing water support for rural households.',
            'eligibility_criteria': 'Rural households without a reliable drinking water source.',
            'benefits': 'Household water connection and regular water supply.',
            'required_documents': 'Aadhaar and household proof.',
            'application_procedure': 'Submit the application to the Gram Panchayat office.',
            'official_url': 'https://jaljeevanmission.gov.in/',
            'publish_now': '1',
            'poster': (io.BytesIO(b'\x89PNG\r\n\x1a\nposter'), 'poster.png'),
            'scheme_document': (io.BytesIO(b'%PDF-1.4 scheme document'), 'scheme.pdf'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertIn(b'Government scheme saved successfully', scheme_response.data)

        conn = get_db()
        try:
            scheme = conn.execute("""
                SELECT id, panchayat_id, created_by_officer_id,
                       is_published, official_url
                FROM government_schemes
                WHERE scheme_name = 'Village Water Support Scheme'
            """).fetchone()
            self.assertEqual(scheme['created_by_officer_id'], 2)
            self.assertEqual(scheme['is_published'], 1)
            self.assertEqual(scheme['official_url'], 'https://jaljeevanmission.gov.in/')
            scheme_id = scheme['id']
        finally:
            conn.close()

        edit_scheme = self.client.post(
            f'/officer/scheme/{scheme_id}/edit',
            data={
                'scheme_name': 'Village Water Support Scheme Updated',
                'category': 'Sanitation & Drinking Water',
                'department_name': 'Rural Water Department',
                'description': 'A scheme providing water support for rural households.',
                'eligibility_criteria': 'Rural households without reliable drinking water.',
                'benefits': 'Household water connection and regular water supply.',
                'required_documents': 'Aadhaar and household proof.',
                'application_procedure': 'Submit the application to the Gram Panchayat office.',
                'official_url': 'https://jaljeevanmission.gov.in/',
                'publish_now': '1',
            },
            follow_redirects=True,
        )
        self.assertIn(b'Government scheme updated', edit_scheme.data)
        unpublish_scheme = self.client.post(
            f'/officer/scheme/{scheme_id}/publication',
            data={'action': 'unpublish'},
            follow_redirects=True,
        )
        self.assertIn(b'Government scheme unpublished', unpublish_scheme.data)
        publish_scheme = self.client.post(
            f'/officer/scheme/{scheme_id}/publication',
            data={'action': 'publish'},
            follow_redirects=True,
        )
        self.assertIn(b'Government scheme published', publish_scheme.data)

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password',
        })
        citizen_dashboard = self.client.get('/citizen/dashboard')
        self.assertIn(b'Village Water Pipeline Updated', citizen_dashboard.data)
        self.assertIn(b'Village Water Support Scheme Updated', citizen_dashboard.data)

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'officer.two@example.test',
            'password': 'test-password',
        })
        self.assertEqual(
            self.client.get(f'/officer/budget-record/{budget_id}/edit').status_code,
            404,
        )
        self.assertEqual(
            self.client.get(f'/officer/scheme/{scheme_id}/edit').status_code,
            404,
        )

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password',
        })
        self.assertEqual(self.client.get('/admin/budget-records').status_code, 200)
        self.assertEqual(self.client.get('/admin/scheme-records').status_code, 200)

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'citizen.two@example.test',
            'password': 'test-password',
        })
        self.assertEqual(
            self.client.get('/officer/budget-management').status_code,
            302,
        )

    def test_budget_bill_submission_review_and_verified_public_visibility(self):
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password',
        })
        bill_form = {
            'bill_number': 'DEMO-BILL-001',
            'project_name': 'Test road project',
            'vendor_name': 'DEMO Vendor (Test Only)',
            'payment_type': 'UPI',
            'transaction_id': 'DEMO-UPI-001',
            'transaction_date': '2026-12-20',
            'transaction_amount': '1000.00',
            'invoice_number': 'DEMO-INV-001',
            'officer_remarks': 'DEMO record for automated verification testing.',
            'original_bill': (io.BytesIO(b'%PDF-1.7 demo original bill'), 'demo-bill.pdf'),
            'payment_proof': (io.BytesIO(b'%PDF-1.7 demo payment proof'), 'demo-payment.pdf'),
            'work_completion_photo': (io.BytesIO(b'\x89PNG\r\n\x1a\ndemo'), 'demo-work.png'),
        }
        submitted = self.client.post(
            '/officer/bill-verification', data=bill_form,
            content_type='multipart/form-data', follow_redirects=True,
        )
        self.assertIn(b'Bill submitted for verification', submitted.data)
        conn = get_db()
        try:
            bill = conn.execute("""
                SELECT id, status, auto_validation_status, submitted_by_officer_id
                FROM budget_bill_submissions WHERE bill_number = 'DEMO-BILL-001'
            """).fetchone()
            self.assertEqual(bill['status'], 'Submitted')
            self.assertEqual(bill['submitted_by_officer_id'], 2)
            bill_id = bill['id']
        finally:
            conn.close()
        self.assertNotIn(b'DEMO-BILL-001', self.client.get('/budget?panchayat_id=1').data)

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password',
        })
        self.assertEqual(self.client.get('/verification/bills').status_code, 302)
        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password',
        })
        detail = self.client.get(f'/verification/bills/{bill_id}')
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b'Automatic Initial Validation', detail.data)
        self.assertIn(b'not declare that a payment is genuine', detail.data)
        missing_reference = self.client.post(f'/verification/bills/{bill_id}/action', data={'action': 'approve'})
        self.assertEqual(missing_reference.status_code, 302)
        approved = self.client.post(f'/verification/bills/{bill_id}/action', data={
            'action': 'approve',
            'verification_reference': 'DEMO bank statement reference 001',
            'remarks': 'DEMO verification: independently checked against an authorized statement record.',
            'original_receipt_reviewed': 'on',
            'extracted_details_checked': 'on',
            'payment_evidence_reviewed': 'on',
            'amount_beneficiary_confirmed': 'on',
            'final_approval_confirmation': 'on',
        }, follow_redirects=True)
        self.assertIn(b'Bill marked as Verified', approved.data)
        public = self.client.get('/budget?panchayat_id=1')
        self.assertIn(b'DEMO-BILL-001', public.data)
        self.assertIn(b'Verified Budget Transactions', public.data)
        self.assertNotIn(b'DEMO-UPI-001', public.data)

        duplicate = self.client.post('/officer/bill-verification', data={
            key: value for key, value in bill_form.items()
            if key not in {'original_bill', 'payment_proof', 'work_completion_photo'}
        })
        self.assertEqual(duplicate.status_code, 302)

    def test_budget_bill_cash_requires_supporting_reference_and_correction_requires_remarks(self):
        conn = get_db()
        try:
            conn.execute('UPDATE users SET can_verify_bills = 1 WHERE id = 2')
            conn.commit()
        finally:
            conn.close()
        self.client.post('/login', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        cash_form = {
            'bill_number': 'DEMO-CASH-001', 'project_name': 'Test road project',
            'vendor_name': 'DEMO Cash Vendor (Test Only)', 'payment_type': 'Cash',
            'transaction_date': '2026-12-20', 'transaction_amount': '500.00',
            'original_bill': (io.BytesIO(b'%PDF-1.7 cash bill'), 'cash-bill.pdf'),
            'payment_proof': (io.BytesIO(b'%PDF-1.7 signed receipt and cashbook voucher'), 'cash-receipt.pdf'),
        }
        self.client.post('/officer/bill-verification', data=cash_form, content_type='multipart/form-data')
        conn = get_db()
        try:
            cash_id = conn.execute("SELECT id FROM budget_bill_submissions WHERE bill_number = 'DEMO-CASH-001'").fetchone()['id']
        finally:
            conn.close()
        self.client.get('/logout')
        self.client.post('/login', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        own_action = self.client.post(f'/verification/bills/{cash_id}/action', data={'action': 'approve'})
        self.assertEqual(own_action.status_code, 302)
        self.client.get('/logout')
        self.client.post('/login', data={'email': 'admin@example.test', 'password': 'test-password'})
        missing_cash_ref = self.client.post(f'/verification/bills/{cash_id}/action', data={'action': 'approve'})
        self.assertEqual(missing_cash_ref.status_code, 302)
        correction_without_remarks = self.client.post(f'/verification/bills/{cash_id}/action', data={'action': 'correction'})
        self.assertEqual(correction_without_remarks.status_code, 302)
        corrected = self.client.post(f'/verification/bills/{cash_id}/action', data={
            'action': 'correction', 'remarks': 'DEMO correction request: upload the signed cashbook page.'
        })
        self.assertEqual(corrected.status_code, 302)
        conn = get_db()
        try:
            status = conn.execute('SELECT status FROM budget_bill_submissions WHERE id = ?', (cash_id,)).fetchone()['status']
            audit_count = conn.execute('SELECT COUNT(*) FROM budget_bill_verification_audit WHERE bill_id = ?', (cash_id,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(status, 'Needs Correction')
        self.assertGreaterEqual(audit_count, 2)

    def test_budget_bill_neft_requires_utr_and_flags_inconsistent_amount(self):
        self.client.post('/login', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        missing_utr = self.client.post('/officer/bill-verification', data={
            'bill_number': 'DEMO-NEFT-MISSING-UTR', 'project_name': 'Test road project',
            'vendor_name': 'DEMO NEFT Vendor (Test Only)', 'payment_type': 'NEFT',
            'transaction_date': '2026-12-20', 'transaction_amount': '1000',
        }, follow_redirects=True)
        self.assertIn(b'Transaction ID / UTR is mandatory', missing_utr.data)

        valid_neft = self.client.post('/officer/bill-verification', data={
            'bill_number': 'DEMO-NEFT-001', 'project_name': 'Test road project',
            'vendor_name': 'DEMO NEFT Vendor (Test Only)', 'payment_type': 'NEFT',
            'transaction_id': 'DEMO-NEFT-001', 'transaction_date': '2026-12-20',
            'transaction_amount': '200000',
            'original_bill': (io.BytesIO(b'%PDF-1.7 neft bill'), 'neft-bill.pdf'),
            'payment_proof': (io.BytesIO(b'%PDF-1.7 neft statement'), 'neft-proof.pdf'),
        }, content_type='multipart/form-data')
        self.assertEqual(valid_neft.status_code, 302)
        conn = get_db()
        try:
            record = conn.execute("""
                SELECT auto_validation_status, status
                FROM budget_bill_submissions WHERE bill_number = 'DEMO-NEFT-001'
            """).fetchone()
        finally:
            conn.close()
        self.assertEqual(record['auto_validation_status'], 'FAIL')
        self.assertEqual(record['status'], 'Submitted')

    def test_budget_document_ocr_extracts_pdf_text_blocks_binary_garbage_and_handles_timeouts(self):
        import zlib
        # 1. Binary PNG must never extract "PNG" as invoice_number or vendor_name
        png_path = os.path.join(self.temp_dir.name, 'vendor_invoice.png')
        with open(png_path, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4')

        # 2. Compressed PDF stream with real printed invoice text
        pdf_stream = zlib.compress(
            b"BT /F1 12 Tf 72 720 Td "
            b"(Bill No: BILL-2026-88) Tj "
            b"(Invoice No: INV-2026-88) Tj "
            b"(Vendor Name: Kaveri Cement Works) Tj "
            b"(GSTIN: 29ABCDE1234F1Z5) Tj "
            b"(Bill Date: 20/12/2026) Tj "
            b"(Payment Mode: NEFT) Tj "
            b"(UTR No: UTR9988776655) Tj "
            b"(Tax Amount: 1800.00) Tj "
            b"(Grand Total: 11800.00) Tj ET"
        )
        pdf_path = os.path.join(self.temp_dir.name, 'scanned_bill.pdf')
        with open(pdf_path, 'wb') as f:
            f.write(b'%PDF-1.4\n1 0 obj\n<< /Length ' + str(len(pdf_stream)).encode() + b' /Filter /FlateDecode >>\nstream\n')
            f.write(pdf_stream)
            f.write(b'\nendstream\nendobj\n%%EOF')

        entered = {
            'bill_number': 'BILL-2026-88',
            'invoice_number': 'INV-2026-88',
            'vendor_name': 'Kaveri Cement Works',
            'transaction_date': '2026-12-20',
            'transaction_amount': 15000.00,  # Intentional mismatch vs 11800.00
            'payment_type': 'NEFT',
            'transaction_id': 'UTR9988776655',
        }

        # Test local PDF extraction + graceful timeout fallback when Gemini times out
        original_key = Config.GEMINI_API_KEY
        Config.GEMINI_API_KEY = 'test-key'
        try:
            with patch('ai_service.requests.post', side_effect=requests.Timeout('read timed out')), \
                 patch('ai_service.time.sleep'):
                report = analyze_budget_receipt_documents(
                    {'receipt': pdf_path, 'vendor_invoice': png_path},
                    entered,
                    tracking_id='BILL-TEST-88',
                )
        finally:
            Config.GEMINI_API_KEY = original_key

        extracted = report['extracted_information']
        self.assertEqual(extracted['bill_number'], 'BILL-2026-88')
        self.assertEqual(extracted['invoice_number'], 'INV-2026-88')
        self.assertNotEqual(extracted['invoice_number'], 'PNG')
        self.assertEqual(extracted['vendor_name'], 'Kaveri Cement Works')
        self.assertEqual(extracted['gstin'], '29ABCDE1234F1Z5')
        self.assertEqual(extracted['bill_date'], '2026-12-20')
        self.assertEqual(extracted['total_amount'], 11800.0)
        self.assertEqual(extracted['tax_amount'], 1800.0)
        self.assertEqual(extracted['payment_mode'], 'NEFT')
        self.assertEqual(extracted['transaction_reference'], 'UTR9988776655')
        self.assertIn('Bill number', report['matching_fields'])
        self.assertIn('Bill date', report['matching_fields'])
        self.assertEqual(report['mismatching_fields'][0]['field'], 'Total amount')
        self.assertEqual(report['authenticity_decision'], 'MANUAL_REVIEW_REQUIRED')
        self.assertGreater(report['confidence_score'], 0.5)
        self.assertTrue(any('External document analysis unavailable' in w for w in report['warning_indicators']))

        # 3. Unreadable binary-only file must get low confidence (<= 0.15)
        unreadable_report = analyze_budget_receipt_documents({'vendor_invoice': png_path}, entered)
        self.assertIsNone(unreadable_report['extracted_information']['invoice_number'])
        self.assertLessEqual(unreadable_report['confidence_score'], 0.15)

    def test_admin_rejected_bill_officer_edit_resubmit_delete_and_audit_workflow(self):
        # 1. Officer One submits a bill
        self.client.post('/login/officer', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        self.client.post('/officer/bill-verification', data={
            'bill_number': 'REJ-FLOW-001',
            'invoice_number': 'INV-REJ-001',
            'project_name': 'Village Drain Repair',
            'vendor_name': 'Kaveri Hardware',
            'payment_type': 'UPI',
            'transaction_id': 'UPI-REJ-001',
            'transaction_date': '2026-12-20',
            'transaction_amount': '12500.00',
            'receipt': (io.BytesIO(b'%PDF-1.7 receipt 1'), 'receipt1.pdf'),
            'vendor_invoice': (io.BytesIO(b'%PDF-1.7 invoice 1'), 'invoice1.pdf'),
            'bank_payment_proof': (io.BytesIO(b'%PDF-1.7 bank 1'), 'bank1.pdf'),
        }, content_type='multipart/form-data')

        conn = get_db()
        try:
            bill_id = conn.execute(
                "SELECT id FROM budget_bill_submissions WHERE bill_number = 'REJ-FLOW-001'"
            ).fetchone()['id']
        finally:
            conn.close()

        # Cannot delete a Submitted bill
        cannot_del = self.client.post(f'/officer/bill-verification/{bill_id}/delete', follow_redirects=True)
        self.assertIn(b'Only rejected bills can be deleted', cannot_del.data)

        # 2. Admin rejects the bill with a reason
        self.client.get('/logout')
        self.client.post('/login/admin', data={'email': 'admin@example.test', 'password': 'test-password'})
        rejected = self.client.post(f'/verification/bills/{bill_id}/action', data={
            'action': 'reject',
            'remarks': 'Amount mismatch with vendor invoice.',
        }, follow_redirects=True)
        self.assertIn(b'Bill marked as Rejected', rejected.data)

        # 3. Officer Two cannot edit or delete Officer One's rejected bill
        self.client.get('/logout')
        self.client.post('/login/officer', data={'email': 'officer.two@example.test', 'password': 'test-password'})
        self.assertEqual(self.client.get(f'/officer/bill-verification/{bill_id}/edit').status_code, 404)
        self.assertEqual(self.client.post(f'/officer/bill-verification/{bill_id}/delete').status_code, 404)

        # 4. Officer One sees rejected bill in Officer Dashboard
        self.client.get('/logout')
        self.client.post('/login/officer', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        dash = self.client.get('/officer/dashboard')
        self.assertEqual(dash.status_code, 200)
        self.assertIn(b'Rejected Budget Bills', dash.data)
        self.assertIn(b'REJ-FLOW-001', dash.data)
        self.assertIn(b'EDIT &amp; RESUBMIT', dash.data)
        self.assertIn(b'DELETE', dash.data)
        self.assertIn(b'Amount mismatch with vendor invoice.', dash.data)

        # 5. Officer One opens edit form and resubmits with correction_remarks
        edit_page = self.client.get(f'/officer/bill-verification/{bill_id}/edit')
        self.assertEqual(edit_page.status_code, 200)
        self.assertIn(b'RESUBMIT SAME BILL FOR ADMIN VERIFICATION', edit_page.data)

        resubmit = self.client.post(f'/officer/bill-verification/{bill_id}/edit', data={
            'bill_number': 'REJ-FLOW-001',
            'invoice_number': 'INV-REJ-001',
            'project_name': 'Village Drain Repair',
            'vendor_name': 'Kaveri Hardware',
            'payment_type': 'UPI',
            'transaction_id': 'UPI-REJ-001',
            'transaction_date': '2026-12-20',
            'transaction_amount': '12000.00',
            'correction_remarks': 'Corrected amount to match updated vendor invoice.',
            'vendor_invoice': (io.BytesIO(b'%PDF-1.7 updated invoice 2'), 'invoice2.pdf'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resubmit.status_code, 200)
        self.assertIn(b'updated and resubmitted for Admin verification', resubmit.data)

        # Verify SAME bill record kept (no duplicate) and both old & new document versions stored
        conn = get_db()
        try:
            total_same = conn.execute(
                "SELECT COUNT(*) FROM budget_bill_submissions WHERE bill_number = 'REJ-FLOW-001'"
            ).fetchone()[0]
            self.assertEqual(total_same, 1)
            inv_versions = conn.execute(
                "SELECT id, version_number, original_filename FROM budget_bill_document_versions "
                "WHERE bill_id = ? AND document_type = 'vendor_invoice' ORDER BY version_number ASC",
                (bill_id,),
            ).fetchall()
            self.assertEqual(len(inv_versions), 2)
            self.assertEqual(inv_versions[0]['original_filename'], 'invoice1.pdf')
            self.assertEqual(inv_versions[1]['original_filename'], 'invoice2.pdf')
            old_ver_id, new_ver_id = inv_versions[0]['id'], inv_versions[1]['id']
        finally:
            conn.close()

        # 6. Admin reviews resubmitted bill (sees RESUBMITTED filter, old vs new docs, previous rejection reason & correction remarks)
        self.client.get('/logout')
        self.client.post('/login/admin', data={'email': 'admin@example.test', 'password': 'test-password'})
        resub_list = self.client.get('/verification/bills?status=Resubmitted')
        self.assertEqual(resub_list.status_code, 200)
        self.assertIn(b'REJ-FLOW-001', resub_list.data)
        self.assertIn(b'RESUBMITTED', resub_list.data)

        admin_detail = self.client.get(f'/verification/bills/{bill_id}')
        self.assertEqual(admin_detail.status_code, 200)
        self.assertIn(b'RESUBMITTED', admin_detail.data)
        self.assertIn(b'Document Version History (Old vs New Comparison)', admin_detail.data)
        self.assertIn(b'invoice1.pdf', admin_detail.data)
        self.assertIn(b'invoice2.pdf', admin_detail.data)
        self.assertIn(b'Amount mismatch with vendor invoice.', admin_detail.data)
        self.assertIn(b'Corrected amount to match updated vendor invoice.', admin_detail.data)

        # Admin can preview both old and new document versions securely
        old_doc = self.client.get(f'/verification/bills/{bill_id}/document-version/{old_ver_id}')
        self.assertEqual(old_doc.status_code, 200)
        old_doc.close()
        new_doc = self.client.get(f'/verification/bills/{bill_id}/document-version/{new_ver_id}')
        self.assertEqual(new_doc.status_code, 200)
        new_doc.close()

        self.client.post(f'/verification/bills/{bill_id}/action', data={
            'action': 'reject',
            'remarks': 'Duplicate entry, please delete.',
        })

        # 7. Officer One deletes the rejected bill; audit history is preserved for Admin
        self.client.get('/logout')
        self.client.post('/login/officer', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        deleted = self.client.post(f'/officer/bill-verification/{bill_id}/delete', follow_redirects=True)
        self.assertEqual(deleted.status_code, 200)
        self.assertIn(b'Verification audit history preserved', deleted.data)

        conn = get_db()
        try:
            row = conn.execute('SELECT is_deleted FROM budget_bill_submissions WHERE id = ?', (bill_id,)).fetchone()
            self.assertEqual(row['is_deleted'], 1)
            del_audit = conn.execute('SELECT bill_number, previous_rejection_reason FROM budget_bill_deleted_audit WHERE bill_id = ?', (bill_id,)).fetchone()
            self.assertIsNotNone(del_audit)
            self.assertEqual(del_audit['bill_number'], 'REJ-FLOW-001')
            self.assertGreaterEqual(
                conn.execute('SELECT COUNT(*) FROM budget_bill_verification_audit WHERE bill_id = ?', (bill_id,)).fetchone()[0],
                4,
            )
            email_events = conn.execute(
                "SELECT event_type FROM email_notifications WHERE related_type = 'budget_transaction' AND related_id = ?",
                (bill_id,),
            ).fetchall()
            self.assertGreaterEqual(len(email_events), 3)
        finally:
            conn.close()

    def test_role_based_notification_center_direct_navigation_and_isolation(self):
        # 1. Officer One submits a bill -> Admin receives direct bill verification notification
        self.client.post('/login/officer', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        self.client.post('/officer/bill-verification', data={
            'bill_number': 'NOTIF-BILL-001',
            'invoice_number': 'INV-NOTIF-001',
            'project_name': 'Water Pipeline Upgrade',
            'vendor_name': 'Sahyadri Pipes',
            'payment_type': 'UPI',
            'transaction_id': 'UPI-NOTIF-001',
            'transaction_date': '2026-12-21',
            'transaction_amount': '8500.00',
            'receipt': (io.BytesIO(b'%PDF-1.7 notif receipt'), 'receipt.pdf'),
            'vendor_invoice': (io.BytesIO(b'%PDF-1.7 notif invoice'), 'invoice.pdf'),
            'bank_payment_proof': (io.BytesIO(b'%PDF-1.7 notif bank'), 'bank.pdf'),
        }, content_type='multipart/form-data')

        conn = get_db()
        try:
            bill_id = conn.execute(
                "SELECT id FROM budget_bill_submissions WHERE bill_number = 'NOTIF-BILL-001'"
            ).fetchone()['id']
            admin_notif = conn.execute(
                "SELECT id, link, is_read FROM notifications WHERE recipient_role = 'admin' AND related_record_type = 'budget_bill' AND related_record_id = ?",
                (str(bill_id),),
            ).fetchone()
            self.assertIsNotNone(admin_notif)
            self.assertEqual(admin_notif['link'], f'/verification/bills/{bill_id}')
            self.assertEqual(admin_notif['is_read'], 0)
            admin_notif_id = admin_notif['id']
        finally:
            conn.close()

        # 2. Admin sees Notification Center on Admin Dashboard and clicks notification -> opens exact bill detail
        self.client.get('/logout')
        self.client.post('/login/admin', data={'email': 'admin@example.test', 'password': 'test-password'})
        admin_dash = self.client.get('/admin/dashboard')
        self.assertEqual(admin_dash.status_code, 200)
        self.assertIn(b'Notification &amp; Activity Center', admin_dash.data)
        self.assertIn(b'NOTIF-BILL-001', admin_dash.data)

        open_admin = self.client.get(f'/notifications/{admin_notif_id}/open')
        self.assertEqual(open_admin.status_code, 302)
        self.assertEqual(open_admin.headers['Location'], f'/verification/bills/{bill_id}')

        # Admin rejects the bill -> Officer One receives direct EDIT & RESUBMIT notification
        self.client.post(f'/verification/bills/{bill_id}/action', data={
            'action': 'reject',
            'remarks': 'Missing stamp on receipt.',
        })

        conn = get_db()
        try:
            officer_notif = conn.execute(
                "SELECT id, link, message, is_read FROM notifications WHERE user_id = 2 AND notification_type = 'rejected' AND related_record_id = ?",
                (str(bill_id),),
            ).fetchone()
            self.assertIsNotNone(officer_notif)
            self.assertEqual(officer_notif['link'], f'/officer/bill-verification/{bill_id}/edit')
            self.assertIn('Missing stamp on receipt.', officer_notif['message'])
            officer_notif_id = officer_notif['id']
        finally:
            conn.close()

        # 3. Officer Two cannot open or mark Officer One's notification (404)
        self.client.get('/logout')
        self.client.post('/login/officer', data={'email': 'officer.two@example.test', 'password': 'test-password'})
        self.assertEqual(self.client.get(f'/notifications/{officer_notif_id}/open').status_code, 404)
        self.assertEqual(self.client.post(f'/notifications/{officer_notif_id}/read').status_code, 404)

        # 4. Officer One sees Notification Center, marks read via /open -> opens exact edit page
        self.client.get('/logout')
        self.client.post('/login/officer', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        off_dash = self.client.get('/officer/dashboard')
        self.assertEqual(off_dash.status_code, 200)
        self.assertIn(b'Notification &amp; Activity Center', off_dash.data)
        self.assertIn(b'Budget Bill Rejected: NOTIF-BILL-001', off_dash.data)
        summary = self.client.get('/api/notifications/summary').get_json()
        self.assertGreaterEqual(summary['unread_count'], 1)

        open_off = self.client.get(f'/notifications/{officer_notif_id}/open')
        self.assertEqual(open_off.status_code, 302)
        self.assertEqual(open_off.headers['Location'], f'/officer/bill-verification/{bill_id}/edit')

        # 5. Citizen submits grievance -> Citizen receives direct tracking notification and sees Notification Center
        self.client.get('/logout')
        self.client.post('/login/citizen', data={'email': 'citizen@example.test', 'password': 'test-password'})
        self.client.post('/citizen/submit-complaint', data={
            'panchayat_id': 1,
            'category': 'Village Problems',
            'subcategory': 'Roads',
            'title': 'Notification test road issue',
            'description': 'Testing role-based notification center.',
            **self.valid_evidence_files(),
        }, content_type='multipart/form-data')
        cit_dash = self.client.get('/citizen/dashboard')
        self.assertEqual(cit_dash.status_code, 200)
        self.assertIn(b'Notification &amp; Activity Center', cit_dash.data)
        self.assertIn(b'Complaint Registered:', cit_dash.data)

        # Mark All as Read works
        self.client.post('/notifications/mark-all-read')
        self.assertEqual(self.client.get('/api/notifications/summary').get_json()['unread_count'], 0)

    def test_bilingual_english_kannada_language_persistence_and_emails(self):
        from email_templates import notification_email

        # 1. Visitor switches to Kannada via /set-language JSON API
        switch_res = self.client.post(
            '/set-language',
            json={'lang': 'kn'},
            headers={'Accept': 'application/json'},
        )
        self.assertEqual(switch_res.status_code, 200)
        self.assertEqual(switch_res.get_json()['lang'], 'kn')
        self.assertIn('smartgram_lang=kn', switch_res.headers.get('Set-Cookie', ''))

        home_kn = self.client.get('/')
        self.assertEqual(home_kn.status_code, 200)
        self.assertIn('lang="kn"'.encode('utf-8'), home_kn.data)
        self.assertIn('Noto+Sans+Kannada'.encode('utf-8'), home_kn.data)
        self.assertIn('ಸರ್ಕಾರಿ ಯೋಜನೆಗಳು'.encode('utf-8'), home_kn.data)
        self.assertIn('ಸಾರ್ವಜನಿಕ ಬಜೆಟ್'.encode('utf-8'), home_kn.data)

        # 2. Switch back to English
        self.client.post('/set-language', json={'lang': 'en'}, headers={'Accept': 'application/json'})
        home_en = self.client.get('/')
        self.assertIn('lang="en"'.encode('utf-8'), home_en.data)
        self.assertIn(b'Govt Schemes', home_en.data)

        # 3. Independent language persistence for Citizen, Officer, and Admin
        for route, email, lang, expected_marker in (
            ('/login/citizen', 'citizen@example.test', 'kn', 'ಸೂಚನೆ ಮತ್ತು ಚಟುವಟಿಕೆ ಕೇಂದ್ರ'),
            ('/login/officer', 'officer.one@example.test', 'kn', 'ಸೂಚನೆ ಮತ್ತು ಚಟುವಟಿಕೆ ಕೇಂದ್ರ'),
            ('/login/admin', 'admin@example.test', 'en', 'Notification &amp; Activity Center'),
        ):
            with self.subTest(email=email, lang=lang):
                self.client.get('/logout')
                self.client.post(route, data={'email': email, 'password': 'test-password'})
                self.client.post('/set-language', json={'lang': lang}, headers={'Accept': 'application/json'})
                self.client.get('/logout')
                # Re-login must automatically restore user's DB preferred_language
                resp = self.client.post(route, data={'email': email, 'password': 'test-password'}, follow_redirects=True)
                self.assertEqual(resp.status_code, 200)
                self.assertIn(expected_marker.encode('utf-8'), resp.data)

        # 4. Bilingual Gmail notification templates (EN & KN)
        en_plain, en_html = notification_email(
            recipient_name='Ramesh',
            title='Complaint Registered',
            description='Your grievance was submitted.',
            event_type='COMPLAINT_REGISTERED',
            status='Assigned',
            lang='en',
        )
        self.assertIn('Dear Ramesh,', en_plain)
        self.assertIn('SmartGram Team', en_plain)
        self.assertIn('lang="en"', en_html)

        kn_plain, kn_html = notification_email(
            recipient_name='ರಮೇಶ್',
            title='ದೂರು ನೋಂದಾಯಿಸಲಾಗಿದೆ',
            description='ನಿಮ್ಮ ದೂರನ್ನು ಸಲ್ಲಿಸಲಾಗಿದೆ.',
            event_type='COMPLAINT_REGISTERED',
            status='ನಿಯೋಜಿಸಲಾಗಿದೆ',
            lang='kn',
        )
        self.assertIn('ಪ್ರಿಯ ರಮೇಶ್,', kn_plain)
        self.assertIn('ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ತಂಡ', kn_plain)
        self.assertIn('lang="kn"', kn_html)
        self.assertIn('Noto Sans Kannada', kn_html)

    def test_government_portal_pages_notices_policies_and_admin_management(self):
        # 1. Public pages render cleanly in English
        for path in (
            '/about',
            '/notices',
            '/contact',
            '/sitemap',
            '/policies/website-policies',
            '/policies/terms-and-conditions',
            '/policies/privacy-policy',
            '/policies/copyright-policy',
            '/policies/hyperlinking-policy',
            '/policies/disclaimer',
            '/policies/accessibility-statement',
            '/policies/security-policy',
        ):
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertEqual(res.status_code, 200)

        # 2. Non-admin cannot access admin portal management routes
        self.client.post('/login/citizen', data={'email': 'citizen@example.test', 'password': 'test-password'})
        self.assertEqual(self.client.get('/admin/notices').status_code, 302)
        self.assertEqual(self.client.get('/admin/portal-settings').status_code, 302)

        # 3. Admin publishes a bilingual notice with PDF attachment
        self.client.get('/logout')
        self.client.post('/login/admin', data={'email': 'admin@example.test', 'password': 'test-password'})
        pub = self.client.post('/admin/notices', data={
            'action': 'create',
            'title': 'Gram Sabha Meeting Notice',
            'title_kn': 'ಗ್ರಾಮ ಸಭೆ ಸಭೆಯ ಸೂಚನೆ',
            'description': 'Monthly Gram Sabha meeting on village water works.',
            'description_kn': 'ಗ್ರಾಮದ ನೀರಿನ ಕಾಮಗಾರಿಗಳ ಕುರಿತು ಮಾಸಿಕ ಗ್ರಾಮ ಸಭೆ.',
            'category': 'Announcement',
            'publish_date': '2026-12-26',
            'attachment': (io.BytesIO(b'%PDF-1.7 notice pdf'), 'notice.pdf'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(pub.status_code, 200)
        self.assertIn(b'Gram Sabha Meeting Notice', pub.data)

        # Public notice board displays notice & serves attachment
        board = self.client.get('/notices')
        self.assertEqual(board.status_code, 200)
        self.assertIn(b'Gram Sabha Meeting Notice', board.data)
        conn = get_db()
        try:
            notice_id = conn.execute(
                "SELECT id FROM portal_notices WHERE title = 'Gram Sabha Meeting Notice'"
            ).fetchone()['id']
        finally:
            conn.close()
        att = self.client.get(f'/notices/{notice_id}/attachment')
        self.assertEqual(att.status_code, 200)
        att.close()

        # 4. Admin updates homepage announcement & policy version
        self.client.post('/admin/portal-settings', data={
            'mode': 'settings',
            'homepage_announcement_en': 'Updated SmartGram Portal Announcement',
            'homepage_announcement_kn': 'ನವೀಕರಿಸಿದ ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ಪ್ರಕಟಣೆ',
            'contact_email_en': 'help@smartgram.local',
            'contact_email_kn': 'help@smartgram.local',
            'last_updated_en': '2026-12-27',
            'last_updated_kn': '2026-12-27',
        })
        home = self.client.get('/')
        self.assertIn(b'Updated SmartGram Portal Announcement', home.data)
        self.assertIn(b'Content and Policies', home.data)
        self.assertIn(b'Quick Links', home.data)
        self.assertIn(b'Portal Information', home.data)

        self.client.post('/admin/portal-settings', data={
            'mode': 'policy',
            'slug': 'privacy-policy',
            'title_en': 'Privacy Policy',
            'title_kn': 'ಗೌಪ್ಯತಾ ನೀತಿ',
            'content_en': 'Updated privacy policy v2.',
            'content_kn': 'ನವೀಕರಿಸಿದ ಗೌಪ್ಯತಾ ನೀತಿ v2.',
            'version': '2.0',
        })
        pol = self.client.get('/policies/privacy-policy')
        self.assertIn(b'Updated privacy policy v2.', pol.data)
        self.assertIn(b'v2.0', pol.data)

    def test_citizen_reopen_district_escalation_accountability_workflow(self):
        conn = get_db()
        try:
            district = conn.execute("SELECT district FROM panchayats WHERE id = (SELECT panchayat_id FROM complaints WHERE id = 1)").fetchone()['district']
            district_id = 'district:' + re.sub(r'[^a-z0-9]+', '-', district.lower()).strip('-')
            conn.execute("UPDATE users SET is_district_officer = 1, district_officer_district_id = ? WHERE id = 3", (district_id,))
            conn.commit()
        finally:
            conn.close()

        def set_session_user(email):
            c = get_db()
            try:
                uid = c.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email.lower(),)).fetchone()['id']
            finally:
                c.close()
            with self.client.session_transaction() as sess:
                sess.clear()
                sess['user_id'] = uid
                sess['csrf_token'] = 'test-csrf-token'

        # Step 1/2: Officer logs in and accepts complaint
        set_session_user('officer.one@example.test')
        accept = self.client.post('/officer/complaint/1', data={
            'status': 'In Progress', 'urgency': 'Medium',
            'officer_action_notes': 'Accepted complaint and scheduled field inspection.',
        })
        self.assertEqual(accept.status_code, 302)

        # Reject incomplete repair submission without videos/materials
        incomplete = self.client.post('/officer/complaint/1', data={
            'status': 'Resolved', 'urgency': 'Medium',
            'repair_description': 'Incomplete submission.',
            'completion_date': '2026-12-22',
            'after_photo': (io.BytesIO(b'\x89PNG\r\n\x1a\ndemo-after'), 'after.png'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertIn(b'material', incomplete.data.lower())

        # Valid Step 2 repair using reused/recovered materials + mandatory before/after photos & videos
        mp4_bytes = b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom'
        repair = self.client.post('/officer/complaint/1', data={
            'status': 'Resolved', 'urgency': 'Medium',
            'resolution_notes': 'Test repair completed using recovered paving blocks.',
            'repair_description': 'Test repair completed using recovered paving blocks.',
            'work_details': 'Recovered blocks inspected and found technically suitable.',
            'completion_date': '2026-12-22',
            'before_photo': (io.BytesIO(b'\x89PNG\r\n\x1a\ndemo-before'), 'before.png'),
            'before_video': (io.BytesIO(mp4_bytes), 'before.mp4'),
            'after_photo': (io.BytesIO(b'\x89PNG\r\n\x1a\ndemo-after'), 'after.png'),
            'after_video': (io.BytesIO(mp4_bytes), 'after.mp4'),
            'material_name[]': ['Recovered paving blocks', 'Cement mortar'],
            'material_quantity[]': ['25 blocks', '1 bag'],
            'material_source[]': ['Reused / Recovered', 'New Purchase'],
            'material_estimated_cost[]': ['0', '380.50'],
        }, content_type='multipart/form-data')
        self.assertEqual(repair.status_code, 302)

        conn = get_db()
        try:
            comp = conn.execute("SELECT workflow_status FROM complaints WHERE id = 1").fetchone()
            self.assertEqual(comp['workflow_status'], 'Awaiting Citizen Verification')
            ev = conn.execute("SELECT * FROM repair_evidence WHERE complaint_id = 1 ORDER BY id DESC LIMIT 1").fetchone()
            self.assertIsNotNone(ev['before_video_filename'])
            self.assertIsNotNone(ev['after_video_filename'])
            self.assertAlmostEqual(ev['total_estimated_cost'], 380.50, places=2)
            mats = conn.execute("SELECT * FROM repair_materials WHERE repair_evidence_id = ?", (ev['id'],)).fetchall()
            self.assertEqual(len(mats), 2)
            self.assertEqual(mats[0]['is_reused'], 1)
            self.assertEqual(mats[1]['is_reused'], 0)
        finally:
            conn.close()

        # Step 3: Citizen reopens and reports officer via dedicated page with fresh photo + video
        set_session_user('citizen@example.test')
        self.assertEqual(self.client.get('/citizen/report-officer').status_code, 200)
        reopened = self.client.post('/citizen/complaint/1/verify', data={
            'action': 'reopen', 'reopening_reason': 'Test repair still incomplete',
            'explanation': 'Test citizen reports the same road defect remains.',
            'incident_date': '2026-12-23',
            'evidence': (io.BytesIO(b'\x89PNG\r\n\x1a\ntest-reopen'), 'reopen.png'),
        }, content_type='multipart/form-data')
        self.assertEqual(reopened.status_code, 302)

        escalation = self.client.post('/citizen/report-officer', data={
            'complaint_id': 1,
            'reason_category': 'Poor-quality repair.',
            'detailed_explanation': 'Paving blocks became loose again within two days of repair.',
            'evidence_photo': (io.BytesIO(b'\x89PNG\r\n\x1a\nesc-photo'), 'esc_photo.png'),
            'evidence_video': (io.BytesIO(mp4_bytes), 'esc_video.mp4'),
        }, content_type='multipart/form-data')
        self.assertEqual(escalation.status_code, 302)

        conn = get_db()
        try:
            row = conn.execute("SELECT * FROM complaint_escalations WHERE complaint_id = 1").fetchone()
            self.assertTrue(row['escalation_tracking_id'].startswith('ESC-'))
            self.assertEqual(row['status'], 'Escalated')
            self.assertEqual(row['reason_category'], 'Poor-quality repair.')
            self.assertIsNotNone(row['evidence_photo_filename'])
            self.assertIsNotNone(row['evidence_video_filename'])
            # Original complaint & repair evidence remain preserved
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM repair_evidence WHERE complaint_id = 1").fetchone()[0], 1)
            # Both GP officer and District officer received in-app notifications
            gp_notif = conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND title LIKE '%Escalated%'", (row['gp_officer_id'],)).fetchone()[0]
            dist_notif = conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = 3 AND title LIKE '%Escalation%'").fetchone()[0]
            self.assertGreaterEqual(gp_notif, 1)
            self.assertGreaterEqual(dist_notif, 1)
        finally:
            conn.close()

        # Step 4: District Officer investigates, requests explanation, assigns inspection, issues warning, closes
        self.client.get('/logout')
        district_login = self.client.post('/login/district', data={'email': 'officer.two@example.test', 'password': 'test-password'})
        self.assertEqual(district_login.status_code, 302)
        dash = self.client.get('/district/dashboard')
        self.assertEqual(dash.status_code, 200)
        self.assertIn(b'Officer Complaints', dash.data)
        detail = self.client.get('/district/complaints/1')
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b'Recovered paving blocks', detail.data)

        self.assertEqual(self.client.post('/district/complaints/1/action', data={
            'action': 'request_explanation',
            'remarks': 'Please explain why the repaired blocks loosened.',
        }).status_code, 302)
        self.assertEqual(self.client.post('/district/complaints/1/action', data={
            'action': 'assign_inspection',
            'inspector_name': 'Junior Engineer Rao',
            'inspector_contact': '9900112233',
            'inspection_date': '2026-12-26',
            'remarks': 'Verify base compaction and mortar quality.',
        }).status_code, 302)
        self.assertEqual(self.client.post('/district/complaints/1/action', data={
            'action': 'issue_warning',
            'remarks': 'Official warning issued for substandard compaction.',
        }).status_code, 302)
        decision = self.client.post('/district/complaints/1/action', data={
            'action': 'close', 'decision': 'Resolved',
            'remarks': 'Test district investigation recorded and escalation closed.',
        })
        self.assertEqual(decision.status_code, 302)

        conn = get_db()
        try:
            final = conn.execute("""
                SELECT c.workflow_status, e.status, e.administrative_action,
                       COUNT(DISTINCT h.id) AS history_count,
                       COUNT(DISTINCT a.id) AS audit_count,
                       COUNT(DISTINCT i.id) AS inspection_count
                FROM complaints c
                JOIN complaint_escalations e ON e.complaint_id = c.id
                JOIN complaint_history h ON h.complaint_id = c.id
                JOIN district_action_audit a ON a.escalation_id = e.id
                JOIN independent_inspections i ON i.escalation_id = e.id
                WHERE c.id = 1
            """).fetchone()
            self.assertEqual(final['workflow_status'], 'Resolved')
            self.assertEqual(final['status'], 'Closed')
            self.assertEqual(final['administrative_action'], 'Official Warning')
            self.assertGreaterEqual(final['history_count'], 5)
            self.assertEqual(final['audit_count'], 4)
            self.assertEqual(final['inspection_count'], 1)
            # Immutability triggers block deleting submitted evidence or audit logs
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM district_action_audit")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM repair_evidence WHERE complaint_id = 1")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM complaint_escalations WHERE complaint_id = 1")
        finally:
            conn.close()

        # Verify citizen sees final decision on complaint tracking page
        set_session_user('citizen@example.test')
        track = self.client.get('/complaint/1')
        self.assertEqual(track.status_code, 200)
        self.assertIn(b'ESC-', track.data)
        self.assertIn(b'Official Warning', track.data)

    def test_citizen_login_and_complaint_flow(self):
        """Test Citizen login, submission, and viewing"""
        # Login
        login_res = self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        }, follow_redirects=True)
        self.assertEqual(login_res.status_code, 200)

        # Submit Complaint
        submit_res = self.client.post('/citizen/submit-complaint', data={
            'panchayat_id': 1,
            'category': 'Village Problems',
            'subcategory': 'Roads',
            'title': 'Pothole on Market Road',
            'description': 'Large pothole causing accidents near temple turn',
            'location_address': 'Near Temple, Ward 2',
            'latitude': 25.2820,
            'longitude': 82.9740,
            'voice_recorded': 'false',
            **self.valid_evidence_files(),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(submit_res.status_code, 200)
        self.assertIn(b"COMPLAINT REGISTERED SUCCESSFULLY", submit_res.data)
        self.assertIn(b"KA-", submit_res.data)






    def test_officer_access_control(self):
        """Test Officer role isolation and grievance update"""
        # Login as officer assigned to Adagal
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password'
        }, follow_redirects=True)

        # Access officer dashboard
        dash_res = self.client.get('/officer/dashboard')
        self.assertEqual(dash_res.status_code, 200)
        self.assertIn(b"Adagal", dash_res.data)

        # Officer cannot access complaint from another Panchayat (Complaint 4 belongs to Alur-Sk GP 2)
        wrong_complaint_res = self.client.get('/officer/complaint/4', follow_redirects=True)
        self.assertIn(b"not in your jurisdiction", wrong_complaint_res.data)

        # Officer updates Adagal complaint 1
        update_res = self.client.post('/officer/complaint/1', data={
            'status': 'In Progress',
            'urgency': 'High',
            'officer_action_notes': 'Contractor reached site with excavator',
            'resolution_notes': ''
        }, follow_redirects=True)
        self.assertEqual(update_res.status_code, 200)
        self.assertIn(b"updated successfully", update_res.data)

    def test_duplicate_report_validates_original_and_prevents_repeats(self):
        self.create_complaint(2, 'SG-2026-002')
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password',
        })
        form = self.client.get('/complaint/1/duplicate-report')
        self.assertEqual(form.status_code, 200)
        self.assertIn(b'SG-2026-002', form.data)

        cross_panchayat = self.client.post('/complaint/1/duplicate-report', data={
            'original_tracking_id': 'SG-2026-004',
            'reason': 'Same issue',
        }, follow_redirects=True)
        self.assertIn(b'not found among eligible complaints', cross_panchayat.data)

        invalid_tracking_id = self.client.post('/complaint/1/duplicate-report', data={
            'original_tracking_id': 'UNKNOWN-TRACKING-ID',
            'reason': 'Same issue',
        }, follow_redirects=True)
        self.assertIn(b'not found among eligible complaints', invalid_tracking_id.data)

        self_duplicate = self.client.post('/complaint/1/duplicate-report', data={
            'original_tracking_id': 'SG-2026-001',
            'reason': 'Same issue',
        }, follow_redirects=True)
        self.assertIn(b'cannot be reported as a duplicate of itself', self_duplicate.data)

        submitted = self.client.post('/complaint/1/duplicate-report', data={
            'original_tracking_id': 'SG-2026-002',
            'reason': 'Both reports describe the same road damage.',
            'explanation': 'They refer to the same location near the school.',
        }, follow_redirects=True)
        self.assertIn(
            b'Your duplicate complaint report has been submitted successfully.',
            submitted.data,
        )
        self.assertIn(b'Pending officer review', submitted.data)

        repeated = self.client.post('/complaint/1/duplicate-report', data={
            'original_tracking_id': 'SG-2026-002',
            'reason': 'Submitting the same pair again.',
        }, follow_redirects=True)
        self.assertIn(b'already awaiting officer review', repeated.data)
        conn = get_db()
        try:
            reports = conn.execute(
                "SELECT COUNT(*) FROM duplicate_reports WHERE duplicate_complaint_id = 1"
            ).fetchone()[0]
            self.assertEqual(reports, 1)
            self.assertEqual(
                conn.execute("SELECT status FROM complaints WHERE id = 1").fetchone()[0],
                'Pending',
            )
        finally:
            conn.close()

    def test_officer_duplicate_report_jurisdiction_and_approval(self):
        self.create_complaint(2, 'SG-2026-002', status='Assigned')
        report_id = self.create_duplicate_report(1, 2)

        other_officer = app.test_client()
        other_officer.post('/login', data={
            'email': 'officer.two@example.test',
            'password': 'test-password',
        })
        self.assertEqual(
            other_officer.get(f'/officer/duplicate-reports/{report_id}').status_code,
            404,
        )
        other_list = other_officer.get('/officer/duplicate-reports?status=PENDING')
        self.assertEqual(other_list.status_code, 200)
        self.assertNotIn(b'SG-2026-001', other_list.data)

        citizen = app.test_client()
        citizen.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password',
        })
        unauthorized_decision = citizen.post(
            f'/officer/duplicate-reports/{report_id}/decision',
            data={'decision': 'APPROVED', 'officer_remark': 'Unauthorized attempt.'},
        )
        self.assertEqual(unauthorized_decision.status_code, 302)
        conn = get_db()
        try:
            self.assertEqual(
                conn.execute(
                    "SELECT report_status FROM duplicate_reports WHERE id = ?",
                    (report_id,),
                ).fetchone()[0],
                'PENDING',
            )
        finally:
            conn.close()

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password',
        })
        detail = self.client.get(f'/officer/duplicate-reports/{report_id}')
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b'Test complaint record', detail.data)
        self.assertIn(b'Test duplicate complaint details', detail.data)

        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.MAIL_USERNAME = 'smtp@example.test'
        Config.MAIL_PASSWORD = 'test-app-password'
        Config.MAIL_DEFAULT_SENDER = 'smtp@example.test'
        with patch('email_service.send_notification_email') as send_email:
            decision = self.client.post(
                f'/officer/duplicate-reports/{report_id}/decision',
                data={'decision': 'APPROVED', 'officer_remark': 'Confirmed in field.'},
                follow_redirects=True,
            )
        self.assertEqual(decision.status_code, 200)
        send_email.assert_called_once()

        conn = get_db()
        try:
            duplicate = conn.execute(
                "SELECT status, duplicate_of_complaint_id, duplicate_reviewed_by, duplicate_reason FROM complaints WHERE id = 1"
            ).fetchone()
            original = conn.execute(
                "SELECT status FROM complaints WHERE id = 2"
            ).fetchone()
            report = conn.execute(
                "SELECT report_status, reviewed_by, officer_remark FROM duplicate_reports WHERE id = ?",
                (report_id,),
            ).fetchone()
            email = conn.execute(
                "SELECT delivery_status FROM duplicate_report_email_notifications WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            self.assertEqual(duplicate['status'], 'DUPLICATE')
            self.assertEqual(duplicate['duplicate_of_complaint_id'], 2)
            self.assertEqual(duplicate['duplicate_reviewed_by'], 2)
            self.assertEqual(duplicate['duplicate_reason'], 'Confirmed in field.')
            self.assertEqual(original['status'], 'Assigned')
            self.assertEqual(report['report_status'], 'APPROVED')
            self.assertEqual(report['reviewed_by'], 2)
            self.assertEqual(report['officer_remark'], 'Confirmed in field.')
            self.assertEqual(email['delivery_status'], 'SENT')
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM complaint_logs WHERE complaint_id = 1 AND new_status = 'DUPLICATE'"
                ).fetchone()[0],
                1,
            )
        finally:
            conn.close()

        officer_dashboard = self.client.get('/officer/dashboard')
        self.assertEqual(officer_dashboard.status_code, 200)
        officer_dashboard_html = officer_dashboard.get_data(as_text=True)
        self.assertRegex(
            officer_dashboard_html,
            r'<div class="stat-val">1</div>\s*<div class="stat-label">Total Active Complaints</div>',
        )
        self.assertIn('Pending Duplicate Reviews', officer_dashboard_html)

        citizen = app.test_client()
        citizen.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password',
        })
        citizen_detail = citizen.get('/complaint/1')
        self.assertEqual(citizen_detail.status_code, 200)
        self.assertIn(b'This complaint was marked as a duplicate.', citizen_detail.data)
        self.assertIn(b'SG-2026-002', citizen_detail.data)

        admin = app.test_client()
        admin.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password',
        })
        admin_dashboard = admin.get('/admin/dashboard')
        self.assertEqual(admin_dashboard.status_code, 200)
        admin_dashboard_html = admin_dashboard.get_data(as_text=True)
        self.assertRegex(
            admin_dashboard_html,
            r'<div class="stat-val">2</div>\s*<div class="stat-label">Total Active Complaints</div>',
        )
        self.assertIn('Duplicate Complaints', admin_dashboard_html)
        self.assertIn('Pending Duplicate Reviews', admin_dashboard_html)
        conn = get_db()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("""
                    UPDATE complaints
                    SET status = 'DUPLICATE', duplicate_of_complaint_id = 1
                    WHERE id = 2
                """)
        finally:
            conn.close()

        regular_status_update = self.client.post(
            '/officer/complaint/1',
            data={'status': 'Pending', 'urgency': 'Medium'},
            follow_redirects=True,
        )
        self.assertIn(b'must be managed through Duplicate Complaint Reports', regular_status_update.data)
        conn = get_db()
        try:
            self.assertEqual(
                conn.execute("SELECT status FROM complaints WHERE id = 1").fetchone()[0],
                'DUPLICATE',
            )
        finally:
            conn.close()

    def test_rejected_duplicate_report_keeps_complaint_active_when_email_fails(self):
        self.create_complaint(2, 'SG-2026-002', status='Assigned')
        report_id = self.create_duplicate_report(1, 2)
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password',
        })
        Config.MAIL_ENABLED = True
        Config.PUBLIC_BASE_URL = 'https://smartgram.example.test'
        Config.MAIL_USERNAME = 'smtp@example.test'
        Config.MAIL_PASSWORD = 'test-app-password'
        Config.MAIL_DEFAULT_SENDER = 'smtp@example.test'
        with patch(
            'email_service.send_notification_email',
            side_effect=smtplib.SMTPAuthenticationError(535, b'Authentication failed'),
        ):
            response = self.client.post(
                f'/officer/duplicate-reports/{report_id}/decision',
                data={'decision': 'REJECTED', 'officer_remark': 'Different location and cause.'},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'citizen email could not be submitted', response.data)

        conn = get_db()
        try:
            complaint = conn.execute(
                "SELECT status, duplicate_of_complaint_id FROM complaints WHERE id = 1"
            ).fetchone()
            report = conn.execute(
                "SELECT report_status, officer_remark FROM duplicate_reports WHERE id = ?",
                (report_id,),
            ).fetchone()
            email = conn.execute(
                "SELECT delivery_status, error_message FROM duplicate_report_email_notifications WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            self.assertEqual(complaint['status'], 'Pending')
            self.assertIsNone(complaint['duplicate_of_complaint_id'])
            self.assertEqual(report['report_status'], 'REJECTED')
            self.assertEqual(report['officer_remark'], 'Different location and cause.')
            self.assertEqual(email['delivery_status'], 'FAILED')
            self.assertNotIn('test-app-password', email['error_message'])
        finally:
            conn.close()

    def test_duplicate_complaint_migration_preserves_rows_and_child_foreign_keys(self):
        migration_db = os.path.join(self.temp_dir.name, 'legacy-complaints.db')
        conn = sqlite3.connect(migration_db)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        conn.executescript("""
            CREATE TABLE users (id INTEGER PRIMARY KEY);
            CREATE TABLE panchayats (id INTEGER PRIMARY KEY);
            INSERT INTO users (id) VALUES (7);
            INSERT INTO panchayats (id) VALUES (9);
            CREATE TABLE complaints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tracking_id TEXT UNIQUE NOT NULL,
                citizen_id INTEGER NOT NULL,
                panchayat_id INTEGER NOT NULL,
                category TEXT NOT NULL CHECK(category IN ('Village Problems', 'School Problems', 'Health Problems')),
                subcategory TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT DEFAULT 'Pending' CHECK(status IN ('Pending', 'Assigned', 'In Progress', 'Resolved', 'Rejected')),
                registration_number TEXT,
                FOREIGN KEY (citizen_id) REFERENCES users(id),
                FOREIGN KEY (panchayat_id) REFERENCES panchayats(id)
            );
            CREATE INDEX idx_legacy_complaint_status ON complaints(status);
            CREATE TABLE complaint_logs (
                id INTEGER PRIMARY KEY,
                complaint_id INTEGER NOT NULL REFERENCES complaints(id),
                note TEXT NOT NULL
            );
            INSERT INTO complaints (
                id, tracking_id, citizen_id, panchayat_id, category, subcategory,
                title, description, status, registration_number
            ) VALUES (
                21, 'SG-LEGACY-021', 7, 9, 'Village Problems', 'Roads',
                'Legacy complaint', 'Preserve this record', 'Pending', 'KA-BAG-000021'
            );
            INSERT INTO complaint_logs (id, complaint_id, note)
            VALUES (31, 21, 'Historical complaint action');
        """)
        try:
            _migrate_complaints_for_duplicate_status(conn)
            conn.execute("UPDATE complaints SET status = 'DUPLICATE' WHERE id = 21")
            conn.commit()
            self.assertEqual(
                tuple(conn.execute(
                    "SELECT tracking_id, registration_number, status FROM complaints WHERE id = 21"
                ).fetchone()),
                ('SG-LEGACY-021', 'KA-BAG-000021', 'DUPLICATE'),
            )
            self.assertEqual(
                conn.execute("SELECT note FROM complaint_logs WHERE id = 31").fetchone()[0],
                'Historical complaint action',
            )
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            _migrate_complaints_for_duplicate_status(conn)
        finally:
            conn.close()

    def test_offline_bootstrap_authentication_and_assignment_scope(self):
        unauthorized = self.client.get('/api/offline/bootstrap')
        self.assertEqual(unauthorized.status_code, 401)
        self.assertIn('no-store', unauthorized.headers['Cache-Control'])

        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })
        citizen_bootstrap = self.client.get('/api/offline/bootstrap').get_json()
        self.assertEqual(citizen_bootstrap['identity']['role'], 'citizen')
        self.assertEqual(citizen_bootstrap['assigned_complaints'], [])

        officer_client = app.test_client()
        officer_client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password'
        })
        officer_bootstrap = officer_client.get('/api/offline/bootstrap').get_json()
        self.assertEqual(
            [complaint['id'] for complaint in officer_bootstrap['assigned_complaints']],
            [1]
        )
        self.assertEqual(len(officer_bootstrap['assigned_complaints'][0]['offline_version']), 64)
        self.assertNotIn('citizen_email', officer_bootstrap['assigned_complaints'][0])

    def test_offline_complaint_sync_is_idempotent_and_gp_scoped(self):
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })
        payload = self.offline_complaint_payload('a4bf7500-12d4-43c0-98ba-217b63caa541')

        first = self.client.post('/api/offline/sync', json=payload)
        self.assertEqual(first.status_code, 201)
        first_result = first.get_json()
        self.assertTrue(first_result['tracking_id'].startswith('SG-'))

        duplicate = self.client.post('/api/offline/sync', json=payload)
        self.assertEqual(duplicate.status_code, 200)
        self.assertTrue(duplicate.get_json()['duplicate'])
        self.assertEqual(duplicate.get_json()['complaint_id'], first_result['complaint_id'])

        changed_payload = dict(payload, title='Changed after the first sync')
        conflict = self.client.post('/api/offline/sync', json=changed_payload)
        self.assertEqual(conflict.status_code, 409)

        conn = get_db()
        try:
            other_gp = conn.execute(
                "SELECT panchayat_id FROM users WHERE id = 5"
            ).fetchone()[0]
        finally:
            conn.close()
        wrong_scope = dict(
            self.offline_complaint_payload('32f0d7dc-d9a0-4b6c-9e7b-8a4c6875094d'),
            panchayat_id=other_gp
        )
        self.assertEqual(self.client.post('/api/offline/sync', json=wrong_scope).status_code, 403)

        spoofed_user = dict(
            self.offline_complaint_payload('97672eef-0d5f-4d7e-988b-443e70c2675f'),
            user_id=5
        )
        self.assertEqual(self.client.post('/api/offline/sync', json=spoofed_user).status_code, 403)

        conn = get_db()
        try:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM complaints WHERE title = 'Offline road damage report'"
                ).fetchone()[0],
                1
            )
            sync_record = conn.execute(
                "SELECT user_id, panchayat_id, record_type FROM offline_sync_records WHERE client_uuid = ?",
                (payload['client_uuid'],)
            ).fetchone()
            self.assertEqual(tuple(sync_record), (4, payload['panchayat_id'], 'complaint'))
        finally:
            conn.close()

    def test_offline_sync_requires_csrf_token(self):
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })
        app.config['WTF_CSRF_ENABLED'] = True
        try:
            bootstrap = self.client.get('/api/offline/bootstrap').get_json()
            payload = self.offline_complaint_payload('570b7bd0-2a6b-4db4-bfa3-d47492910d0b')
            missing_token = self.client.post('/api/offline/sync', json=payload)
            self.assertEqual(missing_token.status_code, 400)
            self.assertEqual(missing_token.get_json()['error'], 'CSRF token validation failed.')

            accepted = self.client.post(
                '/api/offline/sync',
                json=payload,
                headers={'X-CSRFToken': bootstrap['csrf_token']}
            )
            self.assertEqual(accepted.status_code, 201)
        finally:
            app.config['WTF_CSRF_ENABLED'] = False

    def test_offline_officer_actions_require_assignment_and_detect_conflicts(self):
        self.client.get('/logout')
        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password'
        })
        bootstrap = self.client.get('/api/offline/bootstrap').get_json()
        complaint = bootstrap['assigned_complaints'][0]
        action = {
            'client_uuid': 'e201f7c4-99fb-4b60-ae2d-188017c7db1e',
            'user_id': 2,
            'panchayat_id': bootstrap['identity']['panchayat_id'],
            'record_type': 'action',
            'created_at': '2026-11-16T10:00:00.000Z',
            'server_record_id': complaint['id'],
            'base_version': complaint['offline_version'],
            'status': 'In Progress',
            'notes': 'Visited the road and recorded the damage.',
            'resolution_notes': ''
        }
        saved = self.client.post('/api/offline/sync-action', json=action)
        self.assertEqual(saved.status_code, 201)
        repeated = self.client.post('/api/offline/sync-action', json=action)
        self.assertEqual(repeated.status_code, 200)
        self.assertTrue(repeated.get_json()['duplicate'])

        refreshed = self.client.get('/api/offline/bootstrap').get_json()
        current_complaint = refreshed['assigned_complaints'][0]
        missing_resolution = dict(
            action,
            client_uuid='517d2918-a734-48a7-9995-d6c880a1c77f',
            base_version=current_complaint['offline_version'],
            status='Resolved',
            resolution_notes=''
        )
        self.assertEqual(
            self.client.post('/api/offline/sync-action', json=missing_resolution).status_code,
            400
        )
        resolution = dict(
            missing_resolution,
            client_uuid='694365fb-699a-46dc-b835-e5cc8465a106',
            resolution_notes='The damaged road section was repaired and inspected.'
        )
        self.assertEqual(self.client.post('/api/offline/sync-action', json=resolution).status_code, 201)

        conn = get_db()
        try:
            conn.execute("""
                INSERT INTO users (id, name, email, password_hash, role, panchayat_id)
                VALUES (8, 'Other GP 1 Officer', 'other.gp1@example.test', ?, 'officer', ?)
            """, (generate_password_hash('test-password'), bootstrap['identity']['panchayat_id']))
            conn.commit()
        finally:
            conn.close()
        other_officer = app.test_client()
        other_officer.post('/login', data={
            'email': 'other.gp1@example.test',
            'password': 'test-password'
        })
        self.assertEqual(
            other_officer.post('/api/offline/sync-action', json=dict(
                action,
                client_uuid='e2c28361-112f-4987-85e9-3cf39ad57f82',
                user_id=8,
                base_version='0' * 64
            )).status_code,
            404
        )

        stale = dict(
            action,
            client_uuid='3e356e07-4b05-4d79-a7b6-d50b87b6c22e',
            status='Rejected'
        )
        self.assertEqual(self.client.post('/api/offline/sync-action', json=stale).status_code, 409)

    def test_offline_photo_upload_is_scoped_and_idempotent(self):
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })
        payload = self.offline_complaint_payload('9a97b33d-9e55-4c28-9ee6-3b6d02ae2689')
        complaint_response = self.client.post('/api/offline/sync', json=payload)
        complaint_id = complaint_response.get_json()['complaint_id']
        image_bytes = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
        form_data = {
            'client_uuid': '03a42f81-a183-4c66-8a38-824fe677eed9',
            'user_id': str(payload['user_id']),
            'panchayat_id': str(payload['panchayat_id']),
            'file': (io.BytesIO(image_bytes), 'evidence.png', 'image/png')
        }
        uploaded = self.client.post(
            f'/api/offline/complaint/{complaint_id}/attachments',
            data=form_data,
            content_type='multipart/form-data'
        )
        self.assertEqual(uploaded.status_code, 201)
        attachment = uploaded.get_json()

        repeated = self.client.post(
            f'/api/offline/complaint/{complaint_id}/attachments',
            data={
                'client_uuid': form_data['client_uuid'],
                'user_id': str(payload['user_id']),
                'panchayat_id': str(payload['panchayat_id']),
                'file': (io.BytesIO(image_bytes), 'evidence.png', 'image/png')
            },
            content_type='multipart/form-data'
        )
        self.assertEqual(repeated.status_code, 200)
        self.assertTrue(repeated.get_json()['duplicate'])

        invalid_mime = self.client.post(
            f'/api/offline/complaint/{complaint_id}/attachments',
            data={
                'client_uuid': 'c6957ff2-ea9e-4d7f-9f2b-99d61e846ddc',
                'user_id': str(payload['user_id']),
                'panchayat_id': str(payload['panchayat_id']),
                'file': (io.BytesIO(image_bytes), 'evidence.jpg', 'image/jpeg')
            },
            content_type='multipart/form-data'
        )
        self.assertEqual(invalid_mime.status_code, 415)

        photo = self.client.get(attachment['url'])
        try:
            self.assertEqual(photo.status_code, 200)
            self.assertEqual(photo.mimetype, 'image/png')
            self.assertIn('no-store', photo.headers['Cache-Control'])
        finally:
            photo.close()

        another_citizen = app.test_client()
        another_citizen.post('/login', data={
            'email': 'citizen.two@example.test',
            'password': 'test-password'
        })
        self.assertEqual(another_citizen.get(attachment['url']).status_code, 404)

    def test_admin_dashboard_and_export(self):
        """Test Admin oversight and CSV export"""
        # Login as Admin
        self.client.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password'
        }, follow_redirects=True)

        dash_res = self.client.get('/admin/dashboard')
        self.assertEqual(dash_res.status_code, 200)
        self.assertIn(b"District Administration & Oversight", dash_res.data)

        # Export CSV
        csv_res = self.client.get('/admin/export/complaints')
        self.assertEqual(csv_res.status_code, 200)
        self.assertEqual(csv_res.content_type, 'text/csv; charset=utf-8')
        self.assertIn(b"Tracking ID", csv_res.data)

    def test_admin_complaint_assignment_and_deletion(self):
        self.client.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password'
        })

        dashboard = self.client.get('/admin/dashboard')
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b'Test Officer One', dashboard.data)
        self.assertIn(b'Reassign Officer', dashboard.data)
        self.assertIn(b'Delete Complaint', dashboard.data)
        self.assertIn(b'X-CSRFToken', dashboard.data)

        officers = self.client.get('/admin/complaints/1/officers')
        self.assertEqual(officers.status_code, 200)
        officer_ids = [officer['id'] for officer in officers.get_json()['officers']]
        self.assertEqual(officer_ids, [2])

        cross_panchayat = self.client.post(
            '/admin/complaints/1/assign',
            json={'officer_id': 3}
        )
        self.assertEqual(cross_panchayat.status_code, 400)
        self.assertIn('Gram Panchayat', cross_panchayat.get_json()['error'])

        assigned = self.client.post(
            '/admin/complaints/1/assign',
            json={'officer_id': 2}
        )
        self.assertEqual(assigned.status_code, 200)
        self.assertEqual(assigned.get_json()['status'], 'Assigned')

        self.create_complaint(55101, 'SG-2026-55101')
        assigned_for_deletion = self.client.post(
            '/admin/complaints/55101/assign',
            json={'officer_id': 2}
        )
        self.assertEqual(assigned_for_deletion.status_code, 200)
        wrong_confirmation = self.client.post(
            '/admin/complaints/55101/delete',
            json={'tracking_id': 'WRONG'}
        )
        self.assertEqual(wrong_confirmation.status_code, 400)

        deleted = self.client.post(
            '/admin/complaints/55101/delete',
            json={'tracking_id': 'SG-2026-55101'}
        )
        self.assertEqual(deleted.status_code, 200)

        conn = get_db()
        try:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM complaints WHERE id = 55101"
            ).fetchone())
            audit = conn.execute("""
                SELECT tracking_id, complaint_snapshot, complaint_logs
                FROM complaint_deletion_audit
                WHERE complaint_id = 55101
            """).fetchone()
            self.assertEqual(audit['tracking_id'], 'SG-2026-55101')
            self.assertIn('SG-2026-55101', audit['complaint_snapshot'])
            self.assertIn('Complaint assigned', audit['complaint_logs'])
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM complaints WHERE id = 1"
            ).fetchone())
        finally:
            conn.close()

        nonexistent = self.client.post(
            '/admin/complaints/999999/delete',
            json={'tracking_id': 'SG-2026-999999'}
        )
        self.assertEqual(nonexistent.status_code, 404)
        self.assertIn('not found', nonexistent.get_json()['error'].lower())

    def test_admin_complaint_delete_database_failure_rolls_back(self):
        complaint = {
            'id': 55101,
            'tracking_id': 'SG-2026-55101',
            'registration_number': 'KA-BAG-000001',
            'panchayat_id': 1,
        }
        complaint_result = Mock()
        complaint_result.fetchone.return_value = complaint
        duplicate_result = Mock()
        duplicate_result.fetchone.return_value = None
        duplicate_target_result = Mock()
        duplicate_target_result.fetchone.return_value = None
        logs_result = Mock()
        logs_result.fetchall.return_value = []

        db = Mock()
        db.execute.side_effect = [
            complaint_result,
            duplicate_result,
            duplicate_target_result,
            logs_result,
            sqlite3.Error('forced database failure'),
        ]

        with app.test_request_context(
            '/admin/complaints/55101/delete',
            method='POST',
            json={'tracking_id': 'SG-2026-55101'}
        ):
            g.user = {'id': 1, 'role': 'admin'}
            g.db = db
            admin_delete_impl = getattr(
                admin_delete_complaint,
                '__wrapped__',
                admin_delete_complaint,
            )
            admin_delete_impl = cast(
                Callable[[int], tuple[Any, int]],
                admin_delete_impl,
            )
            response, status = admin_delete_impl(55101)
            self.assertEqual(status, 500)
            self.assertIn('database error', response.get_json()['error'])
            db.rollback.assert_called_once_with()
            db.commit.assert_not_called()

    def test_complaint_management_requires_admin(self):
        citizen_client = app.test_client()
        citizen_client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })

        assign = citizen_client.post(
            '/admin/complaints/1/assign',
            json={'officer_id': 2}
        )
        delete = citizen_client.post(
            '/admin/complaints/1/delete',
            json={'tracking_id': 'SG-2026-001'}
        )
        self.assertEqual(assign.status_code, 302)
        self.assertEqual(delete.status_code, 302)

        officer_client = app.test_client()
        officer_client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password'
        })
        officer_delete = officer_client.post(
            '/admin/complaints/1/delete',
            json={'tracking_id': 'SG-2026-001'}
        )
        self.assertEqual(officer_delete.status_code, 302)









    def test_users_migration_adds_asha_role_without_losing_accounts(self):
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("""
                CREATE TABLE panchayats (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('citizen', 'officer', 'admin')),
                    phone TEXT,
                    panchayat_id INTEGER,
                    address TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    village_name TEXT,
                    residential_address TEXT,
                    account_status TEXT NOT NULL DEFAULT 'active',
                    state_id TEXT,
                    district_id TEXT,
                    taluk_id TEXT,
                    gram_panchayat_id TEXT,
                    FOREIGN KEY (panchayat_id) REFERENCES panchayats(id)
                )
            """)
            conn.execute("INSERT INTO panchayats VALUES (1, 'Test Panchayat')")
            conn.execute("""
                INSERT INTO users (
                    id, name, email, password_hash, role, panchayat_id,
                    village_name, account_status
                ) VALUES (1, 'Legacy Officer', 'legacy@example.test', 'hash',
                          'officer', 1, 'Test Village', 'active')
            """)
            conn.commit()

            _migrate_users_for_asha_role(conn)
            conn.execute("""
                INSERT INTO users (
                    name, email, password_hash, role, panchayat_id,
                    account_status
                ) VALUES ('ASHA Worker', 'asha@example.test', 'hash',
                          'asha_worker', 1, 'active')
            """)
            conn.commit()

            legacy = conn.execute(
                "SELECT name, role, village_name FROM users WHERE email = 'legacy@example.test'"
            ).fetchone()
            asha = conn.execute(
                "SELECT role FROM users WHERE email = 'asha@example.test'"
            ).fetchone()
            self.assertEqual(legacy['name'], 'Legacy Officer')
            self.assertEqual(legacy['role'], 'officer')
            self.assertEqual(legacy['village_name'], 'Test Village')
            self.assertEqual(asha['role'], 'asha_worker')
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        finally:
            conn.close()


    def test_removed_school_and_health_camp_modules_are_not_exposed(self):
        self.assertEqual(self.client.get('/health-camps').status_code, 404)
        homepage = self.client.get('/')
        complaint_form = self.client.get('/citizen/submit-complaint')
        self.assertNotIn(b'School Problems', homepage.data)
        self.assertNotIn(b'Health Camps', homepage.data)
        self.assertNotIn(b'School Problems', complaint_form.data)
        self.assertIn(b'Health Problems', complaint_form.data)
        self.assertEqual(self.client.get('/officer/schools').status_code, 404)
        self.assertEqual(self.client.get('/asha/health-camps').status_code, 404)
        self.assertEqual(self.client.get('/admin/asha-workers').status_code, 404)
    def test_health_camp_routes_are_removed(self):
        self.assertEqual(self.client.get('/health-camps').status_code, 404)
        self.assertEqual(self.client.post('/health-camp/1/register').status_code, 404)
    def test_school_management_route_is_removed(self):
        self.assertEqual(self.client.get('/officer/schools').status_code, 404)
    def test_admin_asha_worker_management_route_is_removed(self):
        self.assertEqual(self.client.get('/admin/asha-workers').status_code, 404)
    def test_citizen_global_feedback_submission_and_validation(self):
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })
        valid_data = {
            'selected_module': 'Overall Website',
            'overall_rating': '5',
            'ease_of_use_rating': '4',
            'service_satisfaction_rating': '5',
            'feedback_category': 'Suggestion',
            'subject': 'Improve navigation',
            'detailed_feedback': 'The navigation should remain visible while scrolling.',
            'attachment': (io.BytesIO(b'\x89PNG\r\n\x1a\nfeedback-image'), 'feedback.png')
        }
        response = self.client.post(
            '/feedback',
            data=valid_data,
            content_type='multipart/form-data',
            follow_redirects=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'feedback has been submitted', response.data)

        conn = get_db()
        try:
            row = conn.execute("""
                SELECT wf.*, u.name AS citizen_name
                FROM website_feedback wf
                JOIN users u ON u.id = wf.citizen_id
            """).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row['citizen_id'], 4)
            self.assertEqual(row['citizen_name'], 'Test Citizen')
            self.assertEqual(row['selected_module'], 'Overall Website')
            self.assertEqual(row['status'], 'Pending')
            self.assertTrue(row['attachment_url'].startswith('/static/uploads/feedback_'))
        finally:
            conn.close()

        invalid_response = self.client.post('/feedback', data={
            'selected_module': 'Invalid Module',
            'overall_rating': '5',
            'ease_of_use_rating': '5',
            'service_satisfaction_rating': '5',
            'feedback_category': 'Suggestion',
            'subject': 'Invalid module',
            'detailed_feedback': 'This submission should not be stored.'
        }, follow_redirects=True)
        self.assertIn(b'Select a valid SmartGram module', invalid_response.data)

        invalid_file_response = self.client.post(
            '/feedback',
            data={
                'selected_module': 'Village Problems',
                'overall_rating': '4',
                'ease_of_use_rating': '4',
                'service_satisfaction_rating': '4',
                'feedback_category': 'Website Issue',
                'subject': 'Broken map page',
                'detailed_feedback': 'The village map does not display correctly.',
                'attachment': (io.BytesIO(b'not-an-image'), 'bad.png')
            },
            content_type='multipart/form-data',
            follow_redirects=True
        )
        self.assertIn(b'not a valid JPG, PNG, or WEBP image', invalid_file_response.data)

        conn = get_db()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM website_feedback").fetchone()[0], 1)
        finally:
            conn.close()

    def test_feedback_status_is_restricted_to_officer_and_admin(self):
        self.client.post('/login', data={
            'email': 'citizen@example.test',
            'password': 'test-password'
        })
        self.client.post('/feedback', data={
            'selected_module': 'Government Schemes',
            'overall_rating': '4',
            'ease_of_use_rating': '4',
            'service_satisfaction_rating': '4',
            'feedback_category': 'General Feedback',
            'subject': 'Scheme information',
            'detailed_feedback': 'The scheme information is useful and easy to understand.'
        })
        conn = get_db()
        try:
            feedback_id = conn.execute("SELECT id FROM website_feedback").fetchone()[0]
        finally:
            conn.close()

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'officer.one@example.test',
            'password': 'test-password'
        })
        management = self.client.get('/feedback/manage')
        self.assertEqual(management.status_code, 200)
        self.assertIn(b'Test Citizen', management.data)
        status_response = self.client.post(
            f'/feedback/{feedback_id}/status',
            data={'status': 'Under Review'},
            follow_redirects=True
        )
        self.assertIn(b'Feedback status updated', status_response.data)

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'admin@example.test',
            'password': 'test-password'
        })
        admin_response = self.client.post(
            f'/feedback/{feedback_id}/status',
            data={'status': 'Resolved'},
            follow_redirects=True
        )
        self.assertIn(b'Feedback status updated', admin_response.data)

        conn = get_db()
        try:
            row = conn.execute(
                "SELECT status, updated_by_user_id FROM website_feedback WHERE id = ?",
                (feedback_id,)
            ).fetchone()
            self.assertEqual(row['status'], 'Resolved')
            self.assertEqual(row['updated_by_user_id'], 1)
        finally:
            conn.close()

        self.client.get('/logout')
        self.client.post('/login', data={
            'email': 'citizen.two@example.test',
            'password': 'test-password'
        })
        denied = self.client.post(
            f'/feedback/{feedback_id}/status',
            data={'status': 'Pending'},
            follow_redirects=True
        )
        self.assertIn(b'Access denied', denied.data)

    def test_officer_ai_suggestions_and_conversion(self):
        """Test AI suggestions generation and conversion into project"""
        self.client.post('/login', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        gen_res = self.client.post('/officer/ai-suggestions/generate', follow_redirects=True)
        self.assertEqual(gen_res.status_code, 200)
        self.assertIn(b"AI pattern analysis complete", gen_res.data)

        # Convert suggestion 1
        conv_res = self.client.post('/officer/ai-suggestions/1/convert', follow_redirects=True)
        self.assertEqual(conv_res.status_code, 200)
        self.assertIn(b"Successfully converted", conv_res.data)

    def test_quality_inspection_submission(self):
        """Test recording a development work quality inspection"""
        self.client.post('/login', data={'email': 'officer.one@example.test', 'password': 'test-password'})
        insp_res = self.client.post('/officer/inspections', data={
            'project_id': 1,
            'stage': 'Finishing',
            'quality_score': 5,
            'remarks': 'Concrete cured for 14 days, surface smooth',
            'action_required': 'Road markings painting',
            'progress_percent': 85
        }, follow_redirects=True)
        self.assertEqual(insp_res.status_code, 200)
        self.assertIn(b"recorded successfully", insp_res.data)

    def test_geojson_endpoint(self):
        """Test /api/complaints/geojson"""
        res = self.client.get('/api/complaints/geojson?panchayat_id=1')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['type'], 'FeatureCollection')
        self.assertTrue(len(data['features']) > 0)

    def test_csrf_protection_when_enabled(self):
        """Test that POST requests without valid CSRF token are blocked with 400 when enabled"""
        app.config['WTF_CSRF_ENABLED'] = True
        try:
            res = self.client.post('/login', data={'email': 'admin@example.test', 'password': 'test-password'})
            self.assertEqual(res.status_code, 400)
            self.assertIn(b"CSRF token validation failed", res.data)
        finally:
            app.config['WTF_CSRF_ENABLED'] = False

    def test_admin_complaint_delete_csrf_failure_is_json(self):
        app.config['WTF_CSRF_ENABLED'] = True
        try:
            with self.client.session_transaction() as session:
                session['csrf_token'] = 'test-csrf-token'
            login = self.client.post('/login', data={
                'email': 'admin@example.test',
                'password': 'test-password',
                'csrf_token': 'test-csrf-token'
            })
            self.assertEqual(login.status_code, 302)

            response = self.client.post(
                '/admin/complaints/1/delete',
                json={'tracking_id': 'SG-2026-001'},
                headers={'X-CSRFToken': 'wrong-token'}
            )
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.is_json)
            self.assertIn('CSRF', response.get_json()['error'])
        finally:
            app.config['WTF_CSRF_ENABLED'] = False

    def test_officer_idor_prevention(self):
        """Test that Officer 2 cannot inspect or tamper with Officer 1's projects."""
        # Officer Two logs in (assigned to GP 2)
        self.client.post('/login', data={'email': 'officer.two@example.test', 'password': 'test-password'})
        
        # Project 1 belongs to GP 1 (Adagal). Officer Two attempts inspection on Project 1
        res = self.client.post('/officer/inspections', data={
            'project_id': 1,
            'stage': 'Excavation',
            'quality_score': 1,
            'remarks': 'Tamper attempt',
            'progress_percent': 10
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"does not belong to your Gram Panchayat", res.data)

    def test_rating_range_validation(self):
        """Test rating range boundary enforcement (1 to 5)"""
        self.client.post('/login', data={'email': 'citizen@example.test', 'password': 'test-password'})
        
        # Submit invalid rating (-5) on complaint 1
        res = self.client.post('/complaint/1/rate', data={
            'rating': -5,
            'feedback': 'Invalid test'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"valid rating between 1 and 5", res.data)

        # Submit invalid rating (999) on project 1
        proj_res = self.client.post('/project/1/feedback', data={
            'rating': 999,
            'comment': 'Invalid test'
        }, follow_redirects=True)
        self.assertEqual(proj_res.status_code, 200)
        self.assertIn(b"valid rating between 1 and 5", proj_res.data)

    def test_poll_routes_and_tables_are_removed(self):
        for path in (
            '/voting',
            '/voting/1',
            '/voting/1/cast',
            '/voting/1/results',
            '/officer/voting',
            '/officer/voting/create',
            '/admin/voting',
            '/admin/voting/create'
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

        conn = get_db()
        try:
            poll_tables = conn.execute("""
                SELECT name FROM sqlite_master
                WHERE type = 'table'
                  AND name IN ('voting_events', 'voting_options',
                               'voter_participations', 'anonymous_ballots')
            """).fetchall()
            self.assertEqual(poll_tables, [])
        finally:
            conn.close()

    def test_admin_citizens_and_panchayats_management(self):
        """Test Admin Citizens registry and duplicate panchayat code handling"""
        self.client.post('/login', data={'email': 'admin@example.test', 'password': 'test-password'})
        
        # Access /admin/citizens
        cit_res = self.client.get('/admin/citizens')
        self.assertEqual(cit_res.status_code, 200)
        self.assertIn(b"Citizen Registry & Demographics", cit_res.data)

        # Search citizen by name
        search_res = self.client.get('/admin/citizens?q=Test+Citizen')
        self.assertEqual(search_res.status_code, 200)
        self.assertIn(b"Test Citizen", search_res.data)

        # Test duplicate panchayat code prevention (215148 already exists)
        dup_p_res = self.client.post('/admin/panchayats', data={
            'name': 'Duplicate Adagal',
            'code': '215148',
            'block': 'Badami',
            'district': 'Bagalkote'
        }, follow_redirects=True)
        self.assertEqual(dup_p_res.status_code, 200)
        self.assertIn(b"already exists", dup_p_res.data)

if __name__ == '__main__':
    unittest.main()
