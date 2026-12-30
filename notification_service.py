from database import get_db
import logging
import uuid

import email_service
from email_templates import notification_email

logger = logging.getLogger(__name__)

EMAIL_EVENT_TYPES = frozenset({
    'CITIZEN_REGISTERED', 'EMAIL_VERIFIED', 'OFFICER_CREATED', 'DISTRICT_OFFICER_CREATED',
    'OFFICER_ACTIVATED', 'OFFICER_SUSPENDED', 'PASSWORD_RESET_REQUESTED',
    'PASSWORD_CHANGED', 'SECURITY_CHANGE',
    'COMPLAINT_REGISTERED', 'COMPLAINT_ASSIGNED', 'COMPLAINT_REASSIGNED',
    'COMPLAINT_ACCEPTED', 'COMPLAINT_REJECTED', 'REPAIR_STARTED',
    'COMPLAINT_STATUS_UPDATED', 'REPAIR_COMPLETED', 'CITIZEN_VERIFICATION_REQUESTED',
    'COMPLAINT_VERIFIED', 'RECURRING_COMPLAINT', 'DUPLICATE_IDENTIFIED',
    'COMPLAINT_ESCALATED', 'DISTRICT_INVESTIGATION', 'DISTRICT_ACTION',
    'EXPLANATION_REQUESTED', 'REWORK_ORDERED', 'OFFICIAL_WARNING',
    'DISCIPLINARY_INITIATED', 'INSPECTION_ASSIGNED',
    'COMPLAINT_CLOSED', 'COMPLAINT_REOPENED', 'BUDGET_CREATED',
    'BUDGET_RECEIPT_UPLOADED', 'BUDGET_RECEIPT_SUBMITTED', 'BUDGET_RECEIPT_APPROVED',
    'BUDGET_RECEIPT_REJECTED', 'BUDGET_UPDATED', 'BUDGET_PUBLISHED',
    'SCHEME_CREATED', 'SCHEME_PUBLISHED', 'SCHEME_UPDATED', 'SCHEME_UNPUBLISHED',
    'SCHEME_APPLICATION_SUBMITTED', 'SCHEME_APPLICATION_APPROVED',
    'SCHEME_APPLICATION_REJECTED', 'SCHEME_DEADLINE', 'OFFICER_ASSIGNED',
    'ADMIN_COMPLAINT_ASSIGNED', 'ADMIN_COMPLAINT_DELETED', 'ADMIN_ACTION',
    'FEEDBACK_SUBMITTED', 'DEVELOPMENT_UPDATE', 'PUBLIC_BUDGET_UPDATE',
})


def dispatch_email(db, settings, *, event_key, event_type, recipient_email,
                   recipient_user_id=None, recipient_name=None, related_type=None,
                   related_id=None, title, description, status=None, reason=None,
                   link=None, support_email=None, preference=None, lang=None):
    """Persist an idempotent post-commit email intent and submit it via the existing Gmail transport."""
    if event_type not in EMAIL_EVENT_TYPES:
        raise ValueError('Unsupported email notification event type.')
    if preference not in {None, 'scheme_updates', 'budget_updates', 'development_updates'}:
        raise ValueError('Unsupported optional email preference.')
    if not email_service.valid_email_address(recipient_email):
        logger.info('Skipping %s notification: recipient address is missing or invalid.', event_type)
        return 'SKIPPED'
    try:
        if preference and recipient_user_id:
            pref = db.execute(
                f'SELECT {preference} FROM email_notification_preferences WHERE user_id = ?',
                (recipient_user_id,),
            ).fetchone()
            if not pref or not pref[preference]:
                return 'SKIPPED'
        effective_lang = str(lang or '').strip().lower()
        if effective_lang not in {'en', 'kn'} and recipient_user_id:
            try:
                lang_row = db.execute(
                    'SELECT preferred_language FROM users WHERE id = ?',
                    (recipient_user_id,),
                ).fetchone()
                if lang_row and lang_row['preferred_language'] in {'en', 'kn'}:
                    effective_lang = lang_row['preferred_language']
            except Exception:
                effective_lang = 'en'
        if effective_lang not in {'en', 'kn'}:
            effective_lang = 'en'
        plain_text, html_body = notification_email(
            recipient_name=recipient_name, title=title, description=description,
            event_type=event_type, related_type=related_type, related_id=related_id,
            status=status, reason=reason, link=link, support_email=support_email,
            lang=effective_lang,
        )
        brand_prefix = 'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್' if effective_lang == 'kn' else 'SmartGram'
        subject = f'{brand_prefix} - {title}'[:240]
        db.execute("""
            INSERT INTO email_notifications (
                event_key, event_type, recipient_user_id, recipient_email,
                related_type, related_id, subject, plain_text, html_body
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_key) DO NOTHING
        """, (event_key, event_type, recipient_user_id, recipient_email.strip(),
              related_type, str(related_id) if related_id is not None else None,
              subject, plain_text, html_body))
        db.commit()
        record = db.execute('SELECT id, delivery_status FROM email_notifications WHERE event_key = ?', (event_key,)).fetchone()
        if not record or record['delivery_status'] == 'SENT':
            return 'SENT' if record else 'MISSING'
        return attempt_email_delivery(db, settings, record['id'])
    except Exception:
        # Email queuing/delivery must never roll back a successful business action.
        logger.exception('Unable to queue %s email notification.', event_type)
        try:
            db.rollback()
        except Exception:
            pass
        return 'FAILED'


def attempt_email_delivery(db, settings, notification_id, force=False):
    """Claim, send, and record a single notification using the configured SMTP transport."""
    token = uuid.uuid4().hex
    try:
        if not settings.get('MAIL_ENABLED'):
            db.execute("""
                UPDATE email_notifications SET delivery_status = 'PENDING',
                    error_message = 'Email notifications are disabled by configuration.',
                    claim_token = NULL, claimed_at = NULL WHERE id = ?
            """, (notification_id,))
            db.commit()
            return 'PENDING'
        if db.in_transaction:
            db.commit()
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM email_notifications WHERE id = ?', (notification_id,)).fetchone()
        if not row:
            db.rollback()
            return 'MISSING'
        if row['delivery_status'] == 'SENT':
            db.commit()
            return 'SENT'
        if row['delivery_status'] == 'FAILED' and not force:
            db.commit()
            return 'FAILED'
        claimed = db.execute("""
            UPDATE email_notifications
            SET delivery_status = 'SENDING', claim_token = ?, claimed_at = CURRENT_TIMESTAMP,
                attempt_count = attempt_count + 1, last_attempt_at = CURRENT_TIMESTAMP,
                error_message = NULL
            WHERE id = ? AND delivery_status IN ('PENDING', 'FAILED')
              AND (claim_token IS NULL OR claimed_at <= datetime('now', '-2 minutes'))
        """, (token, notification_id)).rowcount
        db.commit()
        if not claimed:
            return 'PENDING'
        try:
            email_service.send_notification_email(
                settings, row['recipient_email'], row['subject'], row['plain_text'], row['html_body']
            )
        except Exception as error:
            message = email_service.smtp_error_message(error)[:500]
            db.execute("""
                UPDATE email_notifications SET delivery_status = 'FAILED', error_message = ?,
                    claim_token = NULL, claimed_at = NULL WHERE id = ? AND claim_token = ?
            """, (message, notification_id, token))
            db.commit()
            logger.warning('Email notification %s failed: %s', notification_id, message)
            return 'FAILED'
        db.execute("""
            UPDATE email_notifications SET delivery_status = 'SENT', sent_at = CURRENT_TIMESTAMP,
                error_message = NULL, claim_token = NULL, claimed_at = NULL
            WHERE id = ? AND claim_token = ?
        """, (notification_id, token))
        db.commit()
        return 'SENT'
    except Exception:
        logger.exception('Unable to persist email delivery result for notification %s.', notification_id)
        try:
            db.rollback()
        except Exception:
            pass
        return 'FAILED'


def panchayat_officer_recipients(db, panchayat_id):
    """Return only active officers assigned to the specified Gram Panchayat."""
    return db.execute("""
        SELECT id, name, email FROM users
        WHERE role = 'officer' AND panchayat_id = ? AND account_status = 'active'
          AND COALESCE(is_district_officer, 0) = 0
        ORDER BY id
    """, (panchayat_id,)).fetchall()


def complaint_recipients(db, complaint_id):
    """Resolve the complaint owner and its assigned officer without crossing Panchayats."""
    return db.execute("""
        SELECT c.id, c.tracking_id, c.panchayat_id, c.citizen_id,
               citizen.name AS citizen_name, citizen.email AS citizen_email,
               officer.id AS officer_id, officer.name AS officer_name, officer.email AS officer_email
        FROM complaints c JOIN users citizen ON citizen.id = c.citizen_id
        LEFT JOIN users officer ON officer.id = c.assigned_officer_id
             AND officer.role = 'officer' AND officer.panchayat_id = c.panchayat_id
        WHERE c.id = ?
    """, (complaint_id,)).fetchone()

def send_notification(
    user_id,
    title,
    message,
    link=None,
    notification_type='info',
    recipient_role=None,
    related_record_id=None,
    related_record_type=None,
    event_key=None,
):
    """
    Creates an idempotent in-app notification for the specified user.
    """
    conn = get_db()
    try:
        cursor = conn.cursor()
        if not recipient_role:
            role_row = cursor.execute('SELECT role FROM users WHERE id = ?', (user_id,)).fetchone()
            recipient_role = role_row['role'] if role_row else None
        cursor.execute("""
            INSERT INTO notifications (
                user_id, recipient_role, title, message, link, is_read,
                notification_type, related_record_id, related_record_type, event_key
            )
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
            ON CONFLICT(event_key) WHERE event_key IS NOT NULL DO NOTHING
        """, (
            user_id,
            recipient_role,
            title,
            message,
            link,
            notification_type,
            str(related_record_id) if related_record_id is not None else None,
            related_record_type,
            event_key,
        ))
        conn.commit()
    finally:
        conn.close()


def notify_admins(
    title,
    message,
    link=None,
    notification_type='info',
    related_record_id=None,
    related_record_type=None,
    event_key_prefix=None,
):
    """Send an in-app notification to all active Admin users."""
    conn = get_db()
    try:
        admins = conn.execute(
            "SELECT id FROM users WHERE role = 'admin' AND account_status = 'active' ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    for admin in admins:
        event_key = f'{event_key_prefix}:admin:{admin["id"]}' if event_key_prefix else None
        send_notification(
            user_id=admin['id'],
            title=title,
            message=message,
            link=link,
            notification_type=notification_type,
            recipient_role='admin',
            related_record_id=related_record_id,
            related_record_type=related_record_type,
            event_key=event_key,
        )


def notify_complaint_submission(citizen_user, complaint_id, tracking_id, panchayat_id, category, title):
    if citizen_user:
        user_dict = dict(citizen_user)
        # 1. Citizen notification
        send_notification(
            user_id=user_dict['id'],
            title=f"Complaint Registered: {tracking_id}",
            message=f"Your complaint '{title[:60]}' has been recorded and assigned to your Gram Panchayat.",
            link=f"/complaint/{complaint_id}",
            notification_type="success",
            recipient_role='citizen',
            related_record_id=complaint_id,
            related_record_type='complaint',
            event_key=f"complaint:{complaint_id}:registered:citizen:{user_dict['id']}",
        )
    # 2. Officer notification
    conn = get_db()
    try:
        officers = conn.execute(
            "SELECT id FROM users WHERE role = 'officer' AND panchayat_id = ? AND account_status = 'active'",
            (panchayat_id,),
        ).fetchall()
    finally:
        conn.close()

    for off in officers:
        send_notification(
            user_id=off['id'],
            title=f"New Grievance: {tracking_id}",
            message=f"New {category} grievance registered: '{title[:60]}'. Please review.",
            link=f"/officer/complaint/{complaint_id}",
            notification_type="warning",
            recipient_role='officer',
            related_record_id=complaint_id,
            related_record_type='complaint',
            event_key=f"complaint:{complaint_id}:submitted:officer:{off['id']}",
        )

    # 3. Admin notification
    notify_admins(
        title=f"New Grievance Submitted: {tracking_id}",
        message=f"Citizen submitted a {category} grievance: '{title[:60]}'.",
        link=f"/admin/dashboard#complaint-{complaint_id}",
        notification_type="grievance",
        related_record_id=complaint_id,
        related_record_type='complaint',
        event_key_prefix=f"complaint:{complaint_id}:submitted",
    )


def notify_status_update(complaint, new_status, notes=""):
    complaint_dict = dict(complaint)
    conn = get_db()
    try:
        citizen = conn.execute("SELECT id FROM users WHERE id = ?", (complaint_dict['citizen_id'],)).fetchone()
    finally:
        conn.close()

    if citizen:
        note_text = f" Note: {notes[:100]}" if notes else " Updated by Panchayat Officer."
        notif_type = 'success' if new_status == 'Resolved' else ('danger' if new_status == 'Rejected' else 'status_change')
        send_notification(
            user_id=citizen['id'],
            title=f"Grievance {new_status}: {complaint_dict['tracking_id']}",
            message=f"Status updated to '{new_status}'.{note_text}",
            link=f"/complaint/{complaint_dict['id']}",
            notification_type=notif_type,
            recipient_role='citizen',
            related_record_id=complaint_dict['id'],
            related_record_type='complaint',
        )
