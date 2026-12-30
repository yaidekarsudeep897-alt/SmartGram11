import html
import smtplib
import socket
import ssl
import uuid
from email.message import EmailMessage
from email.utils import formataddr, parseaddr


COMPLAINT_REGISTERED = 'COMPLAINT_REGISTERED'
SUPPORTED_NOTIFICATION_TYPES = {
    COMPLAINT_REGISTERED,
    'COMPLAINT_ASSIGNED',
    'COMPLAINT_UNDER_REVIEW',
    'COMPLAINT_IN_PROGRESS',
    'COMPLAINT_RESOLVED',
}
COMPLAINT_REGISTERED_SUBJECT = 'SmartGram - Complaint Registered Successfully'


def valid_email_address(address):
    if not address or len(address) > 254:
        return False
    parsed_name, parsed_address = parseaddr(address)
    if parsed_name or parsed_address != address or '@' not in parsed_address:
        return False
    local_part, domain = parsed_address.rsplit('@', 1)
    return bool(local_part and domain and '.' in domain and not domain.startswith('.') and not domain.endswith('.'))


class SMTPTimeoutError(TimeoutError):
    def __init__(self, stage):
        super().__init__(stage)
        self.stage = stage


class SMTPDNSResolutionError(Exception):
    pass


class SMTPConnectivityError(Exception):
    def __init__(self, error_type):
        super().__init__(error_type)
        self.error_type = error_type


def gmail_sender_matches_username(username, default_sender):
    username_email = (username or '').strip().casefold()
    sender_email = parseaddr(default_sender or '')[1].strip().casefold()
    return valid_email_address(username_email) and sender_email == username_email


def smtp_error_message(error):
    if isinstance(error, (ValueError, RuntimeError)):
        return str(error)
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return (
            'Gmail authentication failed. Check that MAIL_USERNAME is the full Gmail address, '
            'MAIL_PASSWORD is a current Google App Password, and MAIL_DEFAULT_SENDER matches that account.'
        )
    if isinstance(error, SMTPTimeoutError):
        return (
            f'Gmail SMTP timed out during {error.stage}. Check outbound network access, '
            'firewall/proxy rules, and the SMTP timeout setting.'
        )
    if isinstance(error, SMTPDNSResolutionError) or isinstance(error, socket.gaierror):
        return 'DNS could not resolve smtp.gmail.com. Check the configured DNS resolver and network.'
    if isinstance(error, SMTPConnectivityError):
        return (
            f'TCP connection to smtp.gmail.com:587 failed ({error.error_type}). '
            'Check outbound SMTP firewall or network rules.'
        )
    if isinstance(error, (TimeoutError, socket.timeout)):
        return 'Gmail SMTP operation timed out. Check network access and firewall/proxy rules.'
    if isinstance(error, ConnectionRefusedError):
        return 'TCP connection to smtp.gmail.com:587 was refused. Check outbound SMTP network rules.'
    if isinstance(error, smtplib.SMTPConnectError):
        return 'Gmail rejected the SMTP connection. Check the server and port configuration.'
    if isinstance(error, smtplib.SMTPServerDisconnected):
        return 'Gmail disconnected during SMTP submission. Retry after checking network stability.'
    return f'Gmail SMTP submission failed ({type(error).__name__}).'


def resolve_gmail_smtp():
    try:
        addresses = socket.getaddrinfo(
            'smtp.gmail.com',
            587,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror:
        raise SMTPDNSResolutionError() from None
    if not addresses:
        raise SMTPDNSResolutionError()
    return len({record[4][0] for record in addresses})


def check_gmail_smtp_tcp(timeout):
    try:
        with socket.create_connection(('smtp.gmail.com', 587), timeout=timeout):
            pass
    except (TimeoutError, socket.timeout):
        raise SMTPTimeoutError('TCP connection') from None
    except OSError as error:
        raise SMTPConnectivityError(type(error).__name__) from None


def create_complaint_notification(cursor, complaint_id, citizen_id, recipient_email):
    if recipient_email and not valid_email_address(recipient_email):
        recipient_email = None
    has_email = bool(recipient_email)
    cursor.execute("""
        INSERT INTO complaint_email_notifications (
            complaint_id, citizen_id, recipient_email, subject,
            notification_type, delivery_status, error_message
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(complaint_id, notification_type) DO NOTHING
    """, (
        complaint_id,
        citizen_id,
        recipient_email,
        COMPLAINT_REGISTERED_SUBJECT,
        COMPLAINT_REGISTERED,
        'PENDING' if has_email else 'FAILED',
        None if has_email else 'No valid registered email address is available.',
    ))
    return cursor.execute("""
        SELECT id FROM complaint_email_notifications
        WHERE complaint_id = ? AND notification_type = ?
    """, (complaint_id, COMPLAINT_REGISTERED)).fetchone()['id']


def _email_bodies(details, tracking_url):
    tracking_id = str(details['tracking_id'])
    registration_number = str(details['registration_number'] or 'Not available')
    category = str(details['category'])
    created_at = str(details['created_at'])
    citizen_name = str(details['citizen_name'] or 'Citizen')
    plain_text = (
        "Dear Citizen,\n\n"
        "Your complaint has been successfully registered with SmartGram.\n\n"
        "Complaint Details:\n\n"
        f"Tracking ID: {tracking_id}\n\n"
        f"Registration Number: {registration_number}\n\n"
        f"Complaint Category: {category}\n\n"
        f"Registration Date: {created_at}\n\n"
        "You can use your Tracking ID to check your complaint status through the SmartGram portal.\n\n"
        f"Track Complaint: {tracking_url}\n\n"
        "Thank you for helping improve your Gram Panchayat.\n\n"
        "Regards,\nSmartGram Team"
    )
    escaped = {
        'tracking_id': html.escape(tracking_id),
        'registration_number': html.escape(registration_number),
        'category': html.escape(category),
        'created_at': html.escape(created_at),
        'tracking_url': html.escape(tracking_url, quote=True),
    }
    html_body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px 12px;background:#f1f5f9;font-family:Arial,Helvetica,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:620px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;">
    <tr><td style="padding:28px 32px;background:#991b1b;color:#ffffff;">
      <div style="font-size:13px;font-weight:bold;letter-spacing:1.5px;">SMARTGRAM</div>
      <h1 style="font-size:23px;margin:10px 0 0;">Complaint registered</h1>
    </td></tr>
    <tr><td style="padding:28px 32px;">
      <p style="font-size:16px;margin:0 0 12px;">Dear Citizen,</p>
      <p style="line-height:1.6;color:#475569;margin:0 0 22px;">Your complaint has been successfully registered with SmartGram. Thank you for helping improve your Gram Panchayat.</p>
      <h2 style="font-size:16px;margin:0 0 12px;">Complaint details</h2>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;background:#f8fafc;border:1px solid #e2e8f0;">
        <tr><td style="padding:12px;border-bottom:1px solid #e2e8f0;color:#64748b;">Tracking ID</td><td style="padding:12px;border-bottom:1px solid #e2e8f0;font-weight:bold;">{escaped['tracking_id']}</td></tr>
        <tr><td style="padding:12px;border-bottom:1px solid #e2e8f0;color:#64748b;">Registration Number</td><td style="padding:12px;border-bottom:1px solid #e2e8f0;font-weight:bold;">{escaped['registration_number']}</td></tr>
        <tr><td style="padding:12px;border-bottom:1px solid #e2e8f0;color:#64748b;">Complaint Category</td><td style="padding:12px;border-bottom:1px solid #e2e8f0;">{escaped['category']}</td></tr>
        <tr><td style="padding:12px;color:#64748b;">Registration Date</td><td style="padding:12px;">{escaped['created_at']}</td></tr>
      </table>
      <p style="text-align:center;margin:26px 0;">
        <a href="{escaped['tracking_url']}" style="display:inline-block;background:#991b1b;color:#ffffff;text-decoration:none;padding:13px 22px;border-radius:7px;font-weight:bold;">Track Complaint</a>
      </p>
      <p style="font-size:13px;line-height:1.6;color:#64748b;margin:0;">Use your Tracking ID to check your complaint status through the SmartGram portal.</p>
      <p style="margin:22px 0 0;">Regards,<br><strong>SmartGram Team</strong></p>
    </td></tr>
    <tr><td style="padding:14px 32px;background:#f8fafc;color:#64748b;font-size:12px;">This is an automated registration confirmation from SmartGram.</td></tr>
  </table>
</body>
</html>"""
    return plain_text, html_body


def password_reset_email_content(reset_url):
    safe_reset_url = html.escape(reset_url, quote=True)
    plain_text = (
        "We received a request to reset your SmartGram password.\n\n"
        f"Reset your password using this link: {reset_url}\n\n"
        "This link expires in 30 minutes and can be used only once. "
        "If you did not request a reset, you can ignore this email."
    )
    html_body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px 12px;background:#f1f5f9;font-family:Arial,Helvetica,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;">
    <tr><td style="padding:26px 30px;background:#991b1b;color:#ffffff;">
      <div style="font-size:13px;font-weight:bold;letter-spacing:1.5px;">SMARTGRAM</div>
      <h1 style="font-size:22px;margin:10px 0 0;">Reset your password</h1>
    </td></tr>
    <tr><td style="padding:28px 30px;line-height:1.6;">
      <p>We received a request to reset your SmartGram password.</p>
      <p style="text-align:center;margin:26px 0;">
        <a href="{safe_reset_url}" style="display:inline-block;background:#991b1b;color:#ffffff;text-decoration:none;padding:13px 22px;border-radius:7px;font-weight:bold;">Choose a new password</a>
      </p>
      <p>This link expires in <strong>30 minutes</strong> and can be used only once.</p>
      <p style="font-size:13px;color:#64748b;">If you did not request a password reset, you can ignore this email. Your password will not change.</p>
    </td></tr>
  </table>
</body>
</html>"""
    return 'SmartGram - Password Reset', plain_text, html_body


def registration_otp_email_content(otp):
    """Build the one-time email verification message without exposing the OTP in a URL."""
    safe_otp = html.escape(str(otp))
    plain_text = (
        'Your SmartGram email verification code is: '
        f'{otp}\n\n'
        'This code expires in 5 minutes and can be used only once. '
        'If you did not start a registration, you can ignore this email.\n\n'
        'Regards,\nSmartGram Team'
    )
    html_body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px 12px;background:#f1f5f9;font-family:Arial,Helvetica,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;">
    <tr><td style="padding:26px 30px;background:#991b1b;color:#ffffff;">
      <div style="font-size:13px;font-weight:bold;letter-spacing:1.5px;">SMARTGRAM</div>
      <h1 style="font-size:22px;margin:10px 0 0;">Verify your email address</h1>
    </td></tr>
    <tr><td style="padding:28px 30px;line-height:1.6;">
      <p>Use this one-time code to complete your SmartGram citizen registration:</p>
      <p style="text-align:center;margin:26px 0;font-size:32px;letter-spacing:8px;font-weight:800;color:#991b1b;">{safe_otp}</p>
      <p>This code expires in <strong>5 minutes</strong> and can be used only once.</p>
      <p style="font-size:13px;color:#64748b;">If you did not start a registration, you can ignore this email.</p>
    </td></tr>
  </table>
</body>
</html>"""
    return 'SmartGram - Email Verification Code', plain_text, html_body


def _submit_message(settings, recipient, subject, plain_text, html_body):
    if settings['MAIL_SERVER'].strip().lower() != 'smtp.gmail.com' or settings['MAIL_PORT'] != 587:
        raise ValueError('Gmail SMTP must use smtp.gmail.com on port 587.')
    if not settings['MAIL_USE_TLS'] or settings['MAIL_USE_SSL']:
        raise ValueError('Gmail SMTP must use STARTTLS with MAIL_USE_SSL=false.')
    username = settings['MAIL_USERNAME'].strip()
    password = ''.join(settings['MAIL_PASSWORD'].split())
    if not username or not password or not settings['MAIL_DEFAULT_SENDER']:
        raise ValueError('Gmail SMTP credentials and default sender are required when email is enabled.')
    if not valid_email_address(username):
        raise ValueError('MAIL_USERNAME must contain the full Gmail email address.')
    if not gmail_sender_matches_username(username, settings['MAIL_DEFAULT_SENDER']):
        raise ValueError('MAIL_USERNAME and MAIL_DEFAULT_SENDER must refer to the same Gmail account.')

    sender_name, sender_addr = parseaddr(settings['MAIL_DEFAULT_SENDER'])
    if not sender_name or sender_name.strip().lower() == 'smartgram ai':
        sender_name = 'SmartGram'
    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = formataddr((sender_name, sender_addr or settings['MAIL_DEFAULT_SENDER']))
    message['To'] = recipient
    message.set_content(plain_text)
    message.add_alternative(html_body, subtype='html')

    stage = 'TCP connection'
    try:
        with smtplib.SMTP(
            settings['MAIL_SERVER'],
            settings['MAIL_PORT'],
            timeout=settings['MAIL_TIMEOUT'],
        ) as server:
            stage = 'STARTTLS negotiation'
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            stage = 'authentication'
            server.login(username, password)
            stage = 'message submission'
            server.send_message(message)
    except (TimeoutError, socket.timeout):
        raise SMTPTimeoutError(stage) from None


def duplicate_decision_email_content(notification_type, tracking_id, original_tracking_id, officer_remark):
    safe_tracking_id = html.escape(tracking_id)
    safe_original_tracking_id = html.escape(original_tracking_id)
    safe_officer_remark = html.escape(officer_remark).replace('\n', '<br>')

    if notification_type == 'APPROVED':
        subject = 'SmartGram - Complaint Marked as Duplicate'
        plain_text = (
            'Dear Citizen,\n\n'
            f'Your complaint with Tracking ID {tracking_id} has been reviewed by the Gram Panchayat officer '
            f'and marked as a duplicate of complaint {original_tracking_id}.\n\n'
            'The duplicate complaint has been removed from the active complaint list.\n\n'
            'Thank you,\nSmartGram Team.'
        )
        decision_html = (
            '<p>Your complaint has been reviewed by the Gram Panchayat officer and marked as a duplicate '
            f'of complaint <strong>{safe_original_tracking_id}</strong>.</p>'
            '<p>The duplicate complaint has been removed from the active complaint list.</p>'
        )
    elif notification_type == 'REJECTED':
        subject = 'SmartGram - Duplicate Report Review'
        plain_text = (
            'Dear Citizen,\n\n'
            f'Your duplicate complaint report for Tracking ID {tracking_id} has been reviewed.\n\n'
            'Decision: Duplicate report rejected.\n\n'
            f'Officer remarks: {officer_remark}\n\n'
            'Your complaint remains active in SmartGram.\n\n'
            'Thank you,\nSmartGram Team.'
        )
        decision_html = (
            '<p>Your duplicate complaint report has been reviewed.</p>'
            '<p><strong>Decision:</strong> Duplicate report rejected.</p>'
            f'<p><strong>Officer remarks:</strong><br>{safe_officer_remark}</p>'
            '<p>Your complaint remains active in SmartGram.</p>'
        )
    else:
        raise ValueError('Unsupported duplicate report decision.')

    html_body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin:0;padding:24px;background:#f1f5f9;font-family:Arial,sans-serif;color:#172033;">
  <table role="presentation" style="width:100%;max-width:600px;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;">
    <tr><td style="padding:24px 28px;background:#b5121b;color:#ffffff;font-size:20px;font-weight:700;">SmartGram</td></tr>
    <tr><td style="padding:28px;line-height:1.6;">
      <p>Dear Citizen,</p>
      <p>Your complaint tracking ID is <strong>{safe_tracking_id}</strong>.</p>
      {decision_html}
      <p style="margin-top:24px;">Thank you,<br><strong>SmartGram Team</strong></p>
    </td></tr>
  </table>
</body>
</html>"""
    return subject, plain_text, html_body


def password_reset_otp_email_content(otp):
    """Build the password-reset OTP email; the OTP is never placed in a URL."""
    safe_otp = html.escape(str(otp))
    plain_text = (
        'We received a request to reset your SmartGram password.\n\n'
        f'Your verification code is: {otp}\n\n'
        'This code expires in 5 minutes and can be used only once.\n'
        'Do not share this OTP with anyone. If you did not request this, ignore this email.\n\n'
        'Regards,\nSmartGram Team'
    )
    html_body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px 12px;background:#f1f5f9;font-family:Arial,Helvetica,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;">
    <tr><td style="padding:26px 30px;background:linear-gradient(135deg,#15803d,#16a34a);color:#ffffff;">
      <div style="font-size:13px;font-weight:bold;letter-spacing:1.5px;">SMARTGRAM</div>
      <h1 style="font-size:22px;margin:10px 0 0;">Password reset verification</h1>
    </td></tr>
    <tr><td style="padding:28px 30px;line-height:1.6;">
      <p>We received a request to reset your SmartGram password.</p>
      <p style="text-align:center;margin:26px 0 20px;font-size:34px;letter-spacing:9px;font-weight:800;color:#15803d;">{safe_otp}</p>
      <p>This verification code expires in <strong>5 minutes</strong> and can be used only once.</p>
      <p style="padding:12px 14px;background:#fff7ed;border-left:4px solid #ea580c;color:#9a3412;"><strong>Security warning:</strong> Do not share this OTP with anyone.</p>
      <p style="font-size:13px;color:#64748b;">If you did not request a password reset, you can safely ignore this email.</p>
      <p style="margin-top:24px;">Regards,<br><strong>SmartGram Team</strong></p>
    </td></tr>
  </table>
</body>
</html>"""
    return 'SmartGram - Password Reset Verification Code', plain_text, html_body


def login_otp_email_content(otp):
    """Build the login verification email without putting the OTP in a URL."""
    safe_otp = html.escape(str(otp))
    plain_text = (
        'A sign-in attempt was made for your SmartGram account.\n\n'
        f'Your login verification code is: {otp}\n\n'
        'This code expires in 5 minutes and can be used only once.\n'
        'Security warning: Do not share this OTP with anyone.\n\n'
        'If you did not attempt to sign in, change your password and contact SmartGram support.\n\n'
        'Regards,\nSmartGram Team'
    )
    html_body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px 12px;background:#f1f5f9;font-family:Arial,Helvetica,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;">
    <tr><td style="padding:26px 30px;background:linear-gradient(135deg,#15803d,#16a34a);color:#ffffff;">
      <div style="font-size:13px;font-weight:bold;letter-spacing:1.5px;">SMARTGRAM</div>
      <h1 style="font-size:22px;margin:10px 0 0;">Login verification</h1>
    </td></tr>
    <tr><td style="padding:28px 30px;line-height:1.6;">
      <p>A sign-in attempt was made for your SmartGram account.</p>
      <p style="text-align:center;margin:26px 0 20px;font-size:34px;letter-spacing:9px;font-weight:800;color:#15803d;">{safe_otp}</p>
      <p>This verification code expires in <strong>5 minutes</strong> and can be used only once.</p>
      <p style="padding:12px 14px;background:#fff7ed;border-left:4px solid #ea580c;color:#9a3412;"><strong>Security warning:</strong> Do not share this OTP with anyone.</p>
      <p style="font-size:13px;color:#64748b;">If you did not attempt to sign in, change your password and contact SmartGram support.</p>
      <p style="margin-top:24px;">Regards,<br><strong>SmartGram Team</strong></p>
    </td></tr>
  </table>
</body>
</html>"""
    return 'SmartGram - Login Verification Code', plain_text, html_body


def send_notification_email(settings, recipient, subject, plain_text, html_body):
    if not valid_email_address(recipient):
        raise ValueError('No valid registered email address is available.')
    if not settings['MAIL_ENABLED']:
        raise RuntimeError('Email notifications are disabled by configuration.')
    _submit_message(settings, recipient, subject, plain_text, html_body)


def send_test_email(recipient, settings):
    if not valid_email_address(recipient):
        raise ValueError('Provide a valid test recipient email address.')
    if not settings['MAIL_ENABLED']:
        raise RuntimeError('MAIL_ENABLED must be true before sending a test email.')
    _submit_message(
        settings,
        recipient,
        'SmartGram - SMTP Configuration Test',
        'This is a one-time test email confirming SMTP submission from SmartGram.',
        '<!doctype html><html><body style="font-family:Arial,sans-serif;">'
        '<h1>SmartGram SMTP test</h1>'
        '<p>This one-time message confirms SMTP submission.</p>'
        '</body></html>',
    )


def attempt_complaint_notification(connection, notification_id, tracking_url, settings, force=False):
    if connection.in_transaction:
        connection.commit()
    connection.execute('BEGIN IMMEDIATE')
    notification = connection.execute("""
        SELECT * FROM complaint_email_notifications WHERE id = ?
    """, (notification_id,)).fetchone()
    if not notification:
        connection.rollback()
        return 'MISSING'
    if notification['delivery_status'] == 'SENT':
        connection.commit()
        return 'SENT'
    if notification['delivery_status'] == 'FAILED' and not force:
        connection.commit()
        return 'FAILED'
    if not notification['recipient_email']:
        connection.execute("""
            UPDATE complaint_email_notifications
            SET delivery_status = 'FAILED',
                error_message = 'No valid registered email address is available.',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (notification_id,))
        connection.commit()
        return 'FAILED'
    if not settings['MAIL_ENABLED']:
        connection.execute("""
            UPDATE complaint_email_notifications
            SET delivery_status = 'PENDING',
                error_message = 'Email notifications are disabled by configuration.',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND claim_token IS NULL
        """, (notification_id,))
        connection.commit()
        return 'PENDING'

    claim_token = uuid.uuid4().hex
    claimed = connection.execute("""
        UPDATE complaint_email_notifications
        SET claim_token = ?, claimed_at = CURRENT_TIMESTAMP,
            attempt_count = attempt_count + 1,
            error_message = NULL, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
          AND delivery_status IN ('PENDING', 'FAILED')
          AND (claim_token IS NULL OR claimed_at <= datetime('now', '-2 minutes'))
    """, (claim_token, notification_id)).rowcount
    connection.commit()
    if not claimed:
        return 'PENDING'

    try:
        details = connection.execute("""
            SELECT c.tracking_id, c.registration_number, c.category, c.created_at,
                   u.name AS citizen_name
            FROM complaint_email_notifications n
            JOIN complaints c ON c.id = n.complaint_id
            LEFT JOIN users u ON u.id = n.citizen_id
            WHERE n.id = ?
        """, (notification_id,)).fetchone()
        plain_text, html_body = _email_bodies(details, tracking_url)
        _submit_message(settings, notification['recipient_email'], notification['subject'], plain_text, html_body)
    except Exception as error:
        error_message = smtp_error_message(error)
        connection.execute("""
            UPDATE complaint_email_notifications
            SET delivery_status = 'FAILED',
                error_message = ?, claim_token = NULL, claimed_at = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND claim_token = ?
        """, (error_message, notification_id, claim_token))
        connection.commit()
        raise

    connection.execute("""
        UPDATE complaint_email_notifications
        SET delivery_status = 'SENT', sent_at = CURRENT_TIMESTAMP,
            error_message = NULL, claim_token = NULL, claimed_at = NULL,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND claim_token = ?
    """, (notification_id, claim_token))
    connection.commit()
    return 'SENT'
