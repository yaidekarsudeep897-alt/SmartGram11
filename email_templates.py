"""Reusable, escaped bilingual (English + Kannada) SmartGram email presentation."""
from datetime import datetime
from html import escape

EVENT_LABELS_KN = {
    'CITIZEN_REGISTERED': 'ನಾಗರಿಕ ನೋಂದಣಿ',
    'EMAIL_VERIFIED': 'ಇಮೇಲ್ ಪರಿಶೀಲಿಸಲಾಗಿದೆ',
    'OFFICER_CREATED': 'ಅಧಿಕಾರಿ ಖಾತೆ ರಚಿಸಲಾಗಿದೆ',
    'DISTRICT_OFFICER_CREATED': 'ಜಿಲ್ಲಾ ಅಧಿಕಾರಿ ಖಾತೆ ರಚಿಸಲಾಗಿದೆ',
    'OFFICER_ACTIVATED': 'ಅಧಿಕಾರಿ ಖಾತೆ ಸಕ್ರಿಯಗೊಳಿಸಲಾಗಿದೆ',
    'OFFICER_SUSPENDED': 'ಅಧಿಕಾರಿ ಖಾತೆ ಅಮಾನತುಗೊಳಿಸಲಾಗಿದೆ',
    'PASSWORD_RESET_REQUESTED': 'ಪಾಸ್‌ವರ್ಡ್ ಮರುಹೊಂದಿಸುವ ವಿನಂತಿ',
    'PASSWORD_CHANGED': 'ಪಾಸ್‌ವರ್ಡ್ ಬದಲಾಯಿಸಲಾಗಿದೆ',
    'SECURITY_CHANGE': 'ಭದ್ರತಾ ಬದಲಾವಣೆ',
    'COMPLAINT_REGISTERED': 'ದೂರು ನೋಂದಾಯಿಸಲಾಗಿದೆ',
    'COMPLAINT_ASSIGNED': 'ದೂರು ನಿಯೋಜಿಸಲಾಗಿದೆ',
    'COMPLAINT_REASSIGNED': 'ದೂರು ಮರುನಿಯೋಜಿಸಲಾಗಿದೆ',
    'COMPLAINT_ACCEPTED': 'ದೂರು ಸ್ವೀಕರಿಸಲಾಗಿದೆ',
    'COMPLAINT_REJECTED': 'ದೂರು ತಿರಸ್ಕರಿಸಲಾಗಿದೆ',
    'REPAIR_STARTED': 'ದುರಸ್ತಿ ಪ್ರಾರಂಭಿಸಲಾಗಿದೆ',
    'COMPLAINT_STATUS_UPDATED': 'ದೂರಿನ ಸ್ಥಿತಿ ನವೀಕರಿಸಲಾಗಿದೆ',
    'REPAIR_COMPLETED': 'ದುರಸ್ತಿ ಪೂರ್ಣಗೊಂಡಿದೆ',
    'CITIZEN_VERIFICATION_REQUESTED': 'ನಾಗರಿಕ ಪರಿಶೀಲನೆ ವಿನಂತಿಸಲಾಗಿದೆ',
    'COMPLAINT_VERIFIED': 'ದೂರು ಪರಿಶೀಲಿಸಲಾಗಿದೆ',
    'RECURRING_COMPLAINT': 'ಪುನರಾವರ್ತಿತ ದೂರು',
    'DUPLICATE_IDENTIFIED': 'ನಕಲಿ ದೂರು ಗುರುತಿಸಲಾಗಿದೆ',
    'COMPLAINT_ESCALATED': 'ದೂರು ಮೇಲಧಿಕಾರಿಗಳಿಗೆ ಕಳುಹಿಸಲಾಗಿದೆ',
    'DISTRICT_INVESTIGATION': 'ಜಿಲ್ಲಾ ಮಟ್ಟದ ತನಿಖೆ',
    'DISTRICT_ACTION': 'ಜಿಲ್ಲಾ ಕ್ರಮ',
    'EXPLANATION_REQUESTED': 'ವಿವರಣೆ ವಿನಂತಿಸಲಾಗಿದೆ',
    'REWORK_ORDERED': 'ಮರುದುರಸ್ತಿಗೆ ಆದೇಶಿಸಲಾಗಿದೆ',
    'OFFICIAL_WARNING': 'ಅಧಿಕೃತ ಎಚ್ಚರಿಕೆ ನೀಡಲಾಗಿದೆ',
    'DISCIPLINARY_INITIATED': 'ಶಿಸ್ತು ಕ್ರಮ ಪ್ರಾರಂಭಿಸಲಾಗಿದೆ',
    'INSPECTION_ASSIGNED': 'ಸ್ವತಂತ್ರ ತಪಾಸಣೆ ನಿಯೋಜಿಸಲಾಗಿದೆ',
    'COMPLAINT_CLOSED': 'ದೂರು ಮುಚ್ಚಲಾಗಿದೆ',
    'COMPLAINT_REOPENED': 'ದೂರು ಮರುತೆರೆಯಲಾಗಿದೆ',
    'BUDGET_CREATED': 'ಬಜೆಟ್ ರಚಿಸಲಾಗಿದೆ',
    'BUDGET_RECEIPT_UPLOADED': 'ಬಜೆಟ್ ರಶೀದಿ ಅಪ್‌ಲೋಡ್ ಮಾಡಲಾಗಿದೆ',
    'BUDGET_RECEIPT_SUBMITTED': 'ಬಜೆಟ್ ರಶೀದಿ ಪರಿಶೀಲನೆಗೆ ಸಲ್ಲಿಸಲಾಗಿದೆ',
    'BUDGET_RECEIPT_APPROVED': 'ಬಜೆಟ್ ರಶೀದಿ ಅನುಮೋದಿಸಲಾಗಿದೆ',
    'BUDGET_RECEIPT_REJECTED': 'ಬಜೆಟ್ ರಶೀದಿ ತಿರಸ್ಕರಿಸಲಾಗಿದೆ',
    'BUDGET_UPDATED': 'ಬಜೆಟ್ ನವೀಕರಿಸಲಾಗಿದೆ',
    'BUDGET_PUBLISHED': 'ಬಜೆಟ್ ಪ್ರಕಟಿಸಲಾಗಿದೆ',
    'SCHEME_CREATED': 'ಯೋಜನೆ ರಚಿಸಲಾಗಿದೆ',
    'SCHEME_PUBLISHED': 'ಯೋಜನೆ ಪ್ರಕಟಿಸಲಾಗಿದೆ',
    'SCHEME_UPDATED': 'ಯೋಜನೆ ನವೀಕರಿಸಲಾಗಿದೆ',
    'SCHEME_UNPUBLISHED': 'ಯೋಜನೆ ಹಿಂಪಡೆಯಲಾಗಿದೆ',
    'SCHEME_APPLICATION_SUBMITTED': 'ಯೋಜನೆ ಅರ್ಜಿ ಸಲ್ಲಿಸಲಾಗಿದೆ',
    'SCHEME_APPLICATION_APPROVED': 'ಯೋಜನೆ ಅರ್ಜಿ ಅನುಮೋದಿಸಲಾಗಿದೆ',
    'SCHEME_APPLICATION_REJECTED': 'ಯೋಜನೆ ಅರ್ಜಿ ತಿರಸ್ಕರಿಸಲಾಗಿದೆ',
    'SCHEME_DEADLINE': 'ಯೋಜನೆ ಕೊನೆಯ ದಿನಾಂಕ',
    'OFFICER_ASSIGNED': 'ಅಧಿಕಾರಿ ನಿಯೋಜಿಸಲಾಗಿದೆ',
    'ADMIN_COMPLAINT_ASSIGNED': 'ಆಡಳಿತಾಧಿಕಾರಿಯಿಂದ ದೂರು ನಿಯೋಜನೆ',
    'ADMIN_COMPLAINT_DELETED': 'ಆಡಳಿತಾಧಿಕಾರಿಯಿಂದ ದೂರು ಅಳಿಸಲಾಗಿದೆ',
    'ADMIN_ACTION': 'ಆಡಳಿತ ಕ್ರಮ',
    'FEEDBACK_SUBMITTED': 'ಪ್ರತಿಕ್ರಿಯೆ ಸಲ್ಲಿಸಲಾಗಿದೆ',
    'DEVELOPMENT_UPDATE': 'ಅಭಿವೃದ್ಧಿ ನವೀಕರಣ',
    'PUBLIC_BUDGET_UPDATE': 'ಸಾರ್ವಜನಿಕ ಬಜೆಟ್ ನವೀಕರಣ',
}


def notification_email(*, recipient_name, title, description, event_type,
                       related_type=None, related_id=None, status=None,
                       reason=None, link=None, support_email=None, created_at=None,
                       lang='en'):
    is_kn = str(lang or 'en').strip().lower() == 'kn'
    name = (recipient_name or '').strip() or ('ನಾಗರಿಕರೇ' if is_kn else 'there')
    timestamp = created_at or datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')

    if is_kn:
        greeting = f'ಪ್ರಿಯ {name},'
        brand = 'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್'
        event_label = EVENT_LABELS_KN.get(event_type, event_type.replace('_', ' ').title())
        details = [
            ('ಘಟನೆ', event_label),
            ('ದಾಖಲೆ', f'{related_type.title()} #{related_id}' if related_type and related_id else None),
            ('ಪ್ರಸ್ತುತ ಸ್ಥಿತಿ', status),
            ('ಕಾರಣ', reason),
            ('ದಿನಾಂಕ ಮತ್ತು ಸಮಯ', timestamp),
        ]
        view_text = 'ವಿವರಗಳನ್ನು ನೋಡಿ'
        regards = 'ಧನ್ಯವಾದಗಳು,'
        team = 'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ತಂಡ'
        support_label = 'ಸಹಾಯ'
        html_lang = 'kn'
    else:
        greeting = f'Dear {name},'
        brand = 'SMARTGRAM'
        event_label = event_type.replace('_', ' ').title()
        details = [
            ('Event', event_label),
            ('Record', f'{related_type.title()} #{related_id}' if related_type and related_id else None),
            ('Current status', status),
            ('Reason', reason),
            ('Date and time', timestamp),
        ]
        view_text = 'View details'
        regards = 'Regards,'
        team = 'SmartGram Team'
        support_label = 'Support'
        html_lang = 'en'

    plain_lines = [greeting, '', title, '', description]
    for label, value in details:
        if value:
            plain_lines.append(f'{label}: {value}')
    if link:
        plain_lines.extend(['', f'{view_text}: {link}'])
    plain_lines.extend(['', regards, team])
    if support_email:
        plain_lines.append(f'{support_label}: {support_email}')

    rows = ''.join(
        f'<tr><td style="padding:10px;border-bottom:1px solid #e2e8f0;color:#64748b">{escape(label)}</td>'
        f'<td style="padding:10px;border-bottom:1px solid #e2e8f0">{escape(str(value))}</td></tr>'
        for label, value in details if value
    )
    link_html = (
        f'<p style="margin:24px 0"><a href="{escape(link, quote=True)}" '
        f'style="background:#991b1b;color:#fff;padding:12px 18px;border-radius:6px;text-decoration:none">{escape(view_text)}</a></p>'
    ) if link else ''
    support_html = f'<p style="font-size:12px;color:#64748b">{escape(support_label)}: {escape(support_email)}</p>' if support_email else ''
    html_body = f'''<!doctype html><html lang="{html_lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px 12px;background:#f1f5f9;font-family:'Noto Sans Kannada',Arial,Helvetica,sans-serif;color:#1e293b">
<table role="presentation" width="100%" style="max-width:620px;margin:auto;background:#fff;border-radius:12px;overflow:hidden">
<tr><td style="padding:24px 30px;background:#991b1b;color:#fff"><strong>{escape(brand)}</strong><h1 style="font-size:22px;margin:10px 0 0">{escape(title)}</h1></td></tr>
<tr><td style="padding:28px 30px;line-height:1.6"><p>{escape(greeting)}</p><p>{escape(description)}</p>
<table role="presentation" width="100%" style="border-collapse:collapse;background:#f8fafc">{rows}</table>{link_html}
<p>{escape(regards)}<br><strong>{escape(team)}</strong></p>{support_html}</td></tr></table></body></html>'''
    return '\n'.join(plain_lines), html_body
