import os
import io
import base64
import csv
import json
import secrets
import hmac
import hashlib
import math
import sqlite3
import re
import unicodedata
import tempfile
import uuid
import click
import smtplib
from urllib.parse import urlsplit
from datetime import datetime, date, timezone
from functools import wraps
from flask import (
    Flask, render_template, request, redirect, url_for,
    flash, session, jsonify, send_file, g, abort
)
from werkzeug.middleware.proxy_fix import ProxyFix


def valid_external_url(value):
    if not value or len(value) > 2048:
        return False
    parsed = urlsplit(value)
    return (
        parsed.scheme in {'http', 'https'}
        and bool(parsed.netloc)
        and parsed.username is None
        and parsed.password is None
    )
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from cryptography.fernet import Fernet, InvalidToken

from config import Config, resolve_public_base_url
from database import get_db, init_db
from ai_service import (
    analyze_complaint_image,
    analyze_budget_receipt_documents,
    classify_complaint_ai,
    generate_ai_development_suggestions_for_panchayat,
)
import notification_service
import email_service
import i18n
from supabase_service import supabase_service

app = Flask(__name__)
app.config.from_object(Config)


@app.template_filter('from_json')
def from_json_filter(value):
    try:
        return json.loads(value or '[]')
    except (TypeError, ValueError):
        return []

if os.environ.get('VERCEL', '').strip().lower() in {'1', 'true', 'yes'}:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Ensure upload directory exists
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

def generate_csrf_token():
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_hex(32)
    return session['csrf_token']

# -------------------------------------------------------------
# Database Connection Lifecycle & Helpers
# -------------------------------------------------------------
@app.before_request
def before_request():
    g.db = get_db()
    g.user = None
    if 'user_id' in session:
        cursor = g.db.cursor()
        cursor.execute("""
            SELECT u.*, p.name as panchayat_name, p.district as panchayat_district, p.code as panchayat_code
            FROM users u
            LEFT JOIN panchayats p ON u.panchayat_id = p.id
            WHERE u.id = ?
        """, (session['user_id'],))
        g.user = cursor.fetchone()

    # Resolve active UI language: logged-in user preference > session > cookie > 'en'
    if g.user and 'preferred_language' in g.user.keys() and g.user['preferred_language'] in i18n.SUPPORTED_LANGUAGES:
        g.lang = g.user['preferred_language']
        if session.get('lang') != g.lang:
            session['lang'] = g.lang
    elif session.get('lang') in i18n.SUPPORTED_LANGUAGES:
        g.lang = session['lang']
    elif request.cookies.get('smartgram_lang') in i18n.SUPPORTED_LANGUAGES:
        g.lang = request.cookies.get('smartgram_lang')
        session['lang'] = g.lang
    else:
        g.lang = 'en'

    # Enforce CSRF token protection on unsafe methods unless explicitly disabled
    if app.config.get('WTF_CSRF_ENABLED', True):
        if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            exempt_paths = ('/api/classify', '/schemes/check')
            if request.path not in exempt_paths:
                token = request.form.get('csrf_token') or request.headers.get('X-CSRFToken') or request.headers.get('X-CSRF-Token')
                expected_token = session.get('csrf_token')
                if not expected_token or not token or not hmac.compare_digest(expected_token, token):
                    if request.path.startswith('/api/offline/'):
                        return jsonify({'error': 'CSRF token validation failed.'}), 400
                    if request.path.startswith('/admin/complaints/'):
                        return jsonify({'error': 'CSRF token validation failed. Refresh the page and try again.'}), 400
                    abort(400, description="CSRF token validation failed. Please refresh and try again.")

@app.teardown_request
def teardown_request(exception=None):
    db = getattr(g, 'db', None)
    if db is not None:
        db.close()

@app.after_request
def prevent_offline_api_caching(response):
    if app.config.get('DEPLOYMENT_HTTPS') and request.is_secure:
        response.headers.setdefault(
            'Strict-Transport-Security',
            'max-age=31536000; includeSubDomains',
        )
    if request.path.startswith('/api/offline/'):
        response.headers['Cache-Control'] = 'no-store, private, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Vary'] = 'Cookie'
    if request.path in {'/forgot-password', '/forgot-password/verify', '/login/verify-otp', '/register/verify-email'} or request.path.startswith('/reset-password/'):
        response.headers['Cache-Control'] = 'no-store, private, max-age=0'
        response.headers['Referrer-Policy'] = 'no-referrer'
    return response

@app.errorhandler(RequestEntityTooLarge)
def handle_request_too_large(error):
    if request.path.startswith('/api/offline/'):
        return offline_json({'error': 'The uploaded request exceeds the permitted size.'}, 413)
    return error.get_response()

@app.errorhandler(BadRequest)
def handle_bad_request(error):
    description = getattr(error, 'description', '') or ''
    if 'CSRF token validation failed' in description:
        return render_template('csrf_error.html'), 400
    return error

@app.context_processor
def inject_global_vars():
    unread_count = 0
    dashboard_notifications = []
    if g.user:
        cursor = g.db.cursor()
        cursor.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0", (g.user['id'],))
        unread_count = cursor.fetchone()[0]
        dashboard_notifications = cursor.execute("""
            SELECT id, title, message, link, is_read, notification_type,
                   related_record_id, related_record_type, created_at
            FROM notifications
            WHERE user_id = ?
            ORDER BY is_read ASC, created_at DESC, id DESC
            LIMIT 6
        """, (g.user['id'],)).fetchall()

    cursor = g.db.cursor()
    cursor.execute("SELECT COUNT(*) FROM panchayats WHERE state = 'Karnataka'")
    panchayat_count = cursor.fetchone()[0]
    portal_settings = _get_portal_settings_dict()
    return {
        'current_user': g.user,
        'unread_notifications_count': unread_count,
        'dashboard_notifications': dashboard_notifications,
        'panchayat_count': panchayat_count,
        'portal_settings': portal_settings,
        'current_year': datetime.now().year,
        'csrf_token': generate_csrf_token,
        'current_lang': i18n.get_current_language(),
        't': i18n.t,
    }


DEFAULT_PORTAL_SETTINGS = {
    'homepage_announcement': (
        'Welcome to SmartGram — Village Problem Management and Development Portal.',
        'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ — ಗ್ರಾಮದ ಸಮಸ್ಯೆ ನಿರ್ವಹಣೆ ಮತ್ತು ಅಭಿವೃದ್ಧಿ ಪೋರ್ಟಲ್‌ಗೆ ಸ್ವಾಗತ.',
    ),
    'contact_email': ('support@smartgram.local', 'support@smartgram.local'),
    'contact_phone': ('Not configured', 'ಲಭ್ಯವಿಲ್ಲ'),
    'contact_address': (
        'Gram Panchayat Facilitation Desk, Karnataka',
        'ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಸಹಾಯ ಕೇಂದ್ರ, ಕರ್ನಾಟಕ',
    ),
    'technical_support': (
        'For technical assistance with SmartGram, use the Feedback or Contact Us page.',
        'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ತಾಂತ್ರಿಕ ಸಹಾಯಕ್ಕಾಗಿ ಪ್ರತಿಕ್ರಿಯೆ ಅಥವಾ ನಮ್ಮನ್ನು ಸಂಪರ್ಕಿಸಿ ಪುಟವನ್ನು ಬಳಸಿ.',
    ),
    'last_updated': ('2026-12-26', '2026-12-26'),
}

DEFAULT_PORTAL_POLICIES = {
    'website-policies': (
        'Website Policies', 'ವೆಬ್‌ಸೈಟ್ ನೀತಿಗಳು',
        'SmartGram is an independent village problem management and development platform built to help citizens and Gram Panchayat officers track grievances, public budgets, and government schemes transparently. This portal does not claim official government authorization unless formally adopted.',
        'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ನಾಗರಿಕರು ಮತ್ತು ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಅಧಿಕಾರಿಗಳು ದೂರುಗಳು, ಸಾರ್ವಜನಿಕ ಬಜೆಟ್ ಮತ್ತು ಸರ್ಕಾರಿ ಯೋಜನೆಗಳನ್ನು ಪಾರದರ್ಶಕವಾಗಿ ನಿರ್ವಹಿಸಲು ಸಹಾಯ ಮಾಡುವ ಸ್ವತಂತ್ರ ಗ್ರಾಮೀಣ ಅಭಿವೃದ್ಧಿ ವೇದಿಕೆಯಾಗಿದೆ.',
    ),
    'terms-and-conditions': (
        'Terms and Conditions', 'ನಿಯಮಗಳು ಮತ್ತು ಷರತ್ತುಗಳು',
        'Users must provide accurate information when registering accounts or submitting village grievances. Misuse, spam, or fabricated evidence may result in complaint rejection or account restriction by authorized administrators.',
        'ಖಾತೆ ನೋಂದಾಯಿಸುವಾಗ ಅಥವಾ ಗ್ರಾಮದ ದೂರುಗಳನ್ನು ಸಲ್ಲಿಸುವಾಗ ಬಳಕೆದಾರರು ನಿಖರವಾದ ಮಾಹಿತಿಯನ್ನು ನೀಡಬೇಕು. ತಪ್ಪು ಮಾಹಿತಿ ಅಥವಾ ದುರುಪಯೋಗದ ವಿರುದ್ಧ ಕ್ರಮ ಕೈಗೊಳ್ಳಬಹುದು.',
    ),
    'privacy-policy': (
        'Privacy Policy', 'ಗೌಪ್ಯತಾ ನೀತಿ',
        'Personal details such as name, email address, phone number, and selected Gram Panchayat are used strictly for authentication, grievance redressal, email notifications, and SmartGram civic services. Passwords are stored using secure cryptographic hashing.',
        'ಹೆಸರು, ಇಮೇಲ್ ವಿಳಾಸ, ಮೊಬೈಲ್ ಸಂಖ್ಯೆ ಮತ್ತು ಆಯ್ಕೆ ಮಾಡಿದ ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ವಿವರಗಳನ್ನು ಲಾಗಿನ್, ದೂರು ಪರಿಹಾರ ಮತ್ತು ಇಮೇಲ್ ಸೂಚನೆಗಳಿಗೆ ಮಾತ್ರ ಬಳಸಲಾಗುತ್ತದೆ. ಪಾಸ್‌ವರ್ಡ್‌ಗಳನ್ನು ಸುರಕ್ಷಿತವಾಗಿ ಎನ್‌ಕ್ರಿಪ್ಟ್ ಮಾಡಿ ಉಳಿಸಲಾಗುತ್ತದೆ.',
    ),
    'copyright-policy': (
        'Copyright Policy', 'ಹಕ್ಕುಸ್ವಾಮ್ಯ ನೀತಿ',
        'Portal design, text, and SmartGram software components are owned by the SmartGram project maintainers. Public records submitted by authorized officers remain subject to applicable local transparency rules.',
        'ಪೋರ್ಟಲ್ ವಿನ್ಯಾಸ, ಪಠ್ಯ ಮತ್ತು ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ತಂತ್ರಾಂಶ ಘಟಕಗಳು ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ನಿರ್ವಾಹಕರಿಗೆ ಸೇರಿವೆ.',
    ),
    'hyperlinking-policy': (
        'Hyperlinking Policy', 'ಹೈಪರ್‌ಲಿಂಕ್ ನೀತಿ',
        'External links to public government scheme portals are provided for citizen convenience. SmartGram is not responsible for the availability or content of external websites.',
        'ಸರ್ಕಾರಿ ಯೋಜನೆಗಳ ಬಾಹ್ಯ ಲಿಂಕ್‌ಗಳನ್ನು ನಾಗರಿಕರ ಅನುಕೂಲಕ್ಕಾಗಿ ನೀಡಲಾಗಿದೆ. ಬಾಹ್ಯ ವೆಬ್‌ಸೈಟ್‌ಗಳ ವಿಷಯಕ್ಕೆ ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ಜವಾಬ್ದಾರಿಯಾಗಿರುವುದಿಲ್ಲ.',
    ),
    'disclaimer': (
        'Disclaimer', 'ಹಕ್ಕು ನಿರಾಕರಣೆ',
        'AI-generated categorizations, image observations, and OCR document checks on SmartGram are advisory aids only. Final complaint resolution and budget payment approvals require independent human verification.',
        'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್‌ನಲ್ಲಿನ AI ವರ್ಗೀಕರಣ, ಚಿತ್ರ ವಿಶ್ಲೇಷಣೆ ಮತ್ತು OCR ಪರಿಶೀಲನೆಗಳು ಸಹಾಯಕ ಮಾಹಿತಿ ಮಾತ್ರ. ಅಂತಿಮ ಅನುಮೋದನೆಗೆ ಮಾನವ ಪರಿಶೀಲನೆ ಅಗತ್ಯವಿದೆ.',
    ),
    'accessibility-statement': (
        'Accessibility Statement', 'ಪ್ರವೇಶಾರ್ಹತೆ ಹೇಳಿಕೆ',
        'SmartGram supports keyboard navigation, responsive mobile layouts, English and Kannada languages, adjustable text sizing (A- / A / A+), and a high-contrast mode.',
        'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ ಕೀಬೋರ್ಡ್ ನ್ಯಾವಿಗೇಶನ್, ಮೊಬೈಲ್ ವಿನ್ಯಾಸ, ಇಂಗ್ಲಿಷ್ ಮತ್ತು ಕನ್ನಡ ಭಾಷೆಗಳು, ಅಕ್ಷರ ಗಾತ್ರ ಬದಲಾವಣೆ (A- / A / A+) ಮತ್ತು ಹೈ-ಕಾಂಟ್ರಾಸ್ಟ್ ಮೋಡ್ ಅನ್ನು ಬೆಂಬಲಿಸುತ್ತದೆ.',
    ),
    'security-policy': (
        'Security Policy', 'ಭದ್ರತಾ ನೀತಿ',
        'SmartGram protects accounts and data using CSRF tokens, role-based access control, HTTP-only session cookies, hashed passwords, single-use password reset tokens, and file signature validation for uploads.',
        'ಸ್ಮಾರ್ಟ್‌ಗ್ರಾಮ್ CSRF ಟೋಕನ್‌ಗಳು, ಪಾತ್ರ ಆಧಾರಿತ ಪ್ರವೇಶ ನಿಯಂತ್ರಣ, ಸುರಕ್ಷಿತ ಕುಕೀಗಳು ಮತ್ತು ಫೈಲ್ ಪರಿಶೀಲನೆಯ ಮೂಲಕ ಡೇಟಾವನ್ನು ರಕ್ಷಿಸುತ್ತದೆ.',
    ),
}


def _get_portal_settings_dict():
    result = {
        key: {'en': vals[0], 'kn': vals[1]}
        for key, vals in DEFAULT_PORTAL_SETTINGS.items()
    }
    try:
        rows = g.db.execute('SELECT setting_key, value_en, value_kn FROM portal_settings').fetchall()
        for row in rows:
            if row['setting_key'] in result:
                result[row['setting_key']] = {
                    'en': row['value_en'] or result[row['setting_key']]['en'],
                    'kn': row['value_kn'] or row['value_en'] or result[row['setting_key']]['kn'],
                }
    except sqlite3.Error:
        pass
    return result


def _get_portal_policy(slug):
    if slug not in DEFAULT_PORTAL_POLICIES:
        return None
    title_en, title_kn, content_en, content_kn = DEFAULT_PORTAL_POLICIES[slug]
    policy = {
        'slug': slug,
        'title_en': title_en,
        'title_kn': title_kn,
        'content_en': content_en,
        'content_kn': content_kn,
        'version': '1.0',
        'updated_at': '2026-12-26',
    }
    try:
        row = g.db.execute('SELECT * FROM portal_policies WHERE slug = ?', (slug,)).fetchone()
        if row:
            policy.update(dict(row))
    except sqlite3.Error:
        pass
    return policy


@app.route('/api/i18n/catalog')
def i18n_catalog_api():
    response = jsonify(i18n.build_phrase_catalog())
    response.headers['Cache-Control'] = 'public, max-age=3600'
    return response


@app.route('/set-language', methods=['POST', 'GET'])
def set_language():
    if request.method == 'POST':
        payload = request.get_json(silent=True) or {}
        requested_lang = payload.get('lang') or request.form.get('lang') or ''
    else:
        requested_lang = request.args.get('lang', '')
    lang = i18n.normalize_language(requested_lang)
    session['lang'] = lang
    if g.user:
        g.db.execute(
            'UPDATE users SET preferred_language = ? WHERE id = ?',
            (lang, g.user['id']),
        )
        g.db.commit()

    is_json = (
        request.is_json
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in (request.headers.get('Accept') or '')
    )
    if is_json:
        response = jsonify({'status': 'ok', 'lang': lang})
    else:
        next_target = safe_next_url(
            request.form.get('next') or request.args.get('next') or request.referrer
        )
        response = redirect(next_target or url_for('index'))
    response.set_cookie(
        'smartgram_lang',
        lang,
        max_age=365 * 24 * 3600,
        httponly=False,
        samesite='Lax',
    )
    return response

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in Config.ALLOWED_EXTENSIONS

def save_complaint_photo_with_metadata(upload):
    if not upload or not upload.filename:
        return None

    original_filename = secure_filename(upload.filename) or 'evidence'
    extension = os.path.splitext(upload.filename)[1].lower().lstrip('.')
    if extension not in {'jpg', 'jpeg', 'png', 'webp', 'pdf'}:
        raise ValueError('Complaint photo evidence must be a JPG, JPEG, PNG, WebP, or PDF file.')

    max_photo_bytes = Config.COMPLAINT_PHOTO_MAX_BYTES
    content = upload.stream.read(max_photo_bytes + 1)
    if not content:
        raise ValueError('The uploaded photo evidence is empty.')
    if len(content) > max_photo_bytes:
        raise ValueError('Complaint photo evidence must be 10 MB or smaller.')

    if extension in {'jpg', 'jpeg', 'png', 'webp'}:
        detected_mime, detected_extension = detect_offline_image(content)
        if not detected_mime or not detected_extension:
            raise ValueError('The uploaded file is not a valid JPG, PNG, or WebP image.')
        if extension == 'jpeg':
            extension = 'jpg'
        if extension != detected_extension.lstrip('.'):
            raise ValueError('The image extension does not match its file contents.')
        content_type = detected_mime
    else:
        if not content.startswith(b'%PDF-'):
            raise ValueError('The uploaded PDF is invalid.')
        content_type = 'application/pdf'

    stored_filename = secure_filename(
        f"complaint_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex}.{extension}"
    )
    destination = os.path.join(app.config['UPLOAD_FOLDER'], stored_filename)
    with open(destination, 'xb') as evidence_file:
        evidence_file.write(content)
    return {
        'stored_filename': stored_filename,
        'original_filename': original_filename,
        'content_type': content_type,
        'file_size': len(content),
    }


def save_complaint_photo(upload):
    saved = save_complaint_photo_with_metadata(upload)
    return saved['stored_filename'] if saved else None


def detect_complaint_video(content, extension):
    if extension in {'mp4', 'mov'}:
        # ISO Base Media File Format (MP4/MOV) starts with size + 'ftyp' box
        if len(content) >= 12 and content[4:8] == b'ftyp':
            return 'video/mp4' if extension == 'mp4' else 'video/quicktime'
        return None
    if extension == 'webm':
        if content.startswith(b'\x1a\x45\xdf\xa3'):
            return 'video/webm'
        return None
    return None


def save_complaint_video(upload):
    if not upload or not upload.filename:
        return None

    original_filename = secure_filename(upload.filename) or 'evidence.mp4'
    extension = os.path.splitext(upload.filename)[1].lower().lstrip('.')
    if extension not in {'mp4', 'mov', 'webm'}:
        raise ValueError('Complaint video evidence must be an MP4, MOV, or WebM file.')

    max_video_bytes = Config.COMPLAINT_VIDEO_MAX_BYTES
    content = upload.stream.read(max_video_bytes + 1)
    if not content:
        raise ValueError('The uploaded video evidence is empty.')
    if len(content) > max_video_bytes:
        raise ValueError(f'Complaint video evidence must be {Config.COMPLAINT_VIDEO_MAX_MB} MB or smaller.')

    content_type = detect_complaint_video(content, extension)
    if not content_type:
        raise ValueError('The uploaded file is not a valid MP4, MOV, or WebM video.')

    stored_filename = secure_filename(
        f"complaint_video_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex}.{extension}"
    )
    destination = os.path.join(app.config['UPLOAD_FOLDER'], stored_filename)
    with open(destination, 'xb') as video_file:
        video_file.write(content)
    return {
        'stored_filename': stored_filename,
        'original_filename': original_filename,
        'content_type': content_type,
        'file_size': len(content),
    }

def persist_complaint_image_analysis(cursor, complaint_id, tracking_id, photo_filename, title, description, category):
    if not photo_filename or os.path.splitext(photo_filename)[1].lower() not in {'.jpg', '.jpeg', '.png', '.webp'}:
        return

    connection = cursor.connection
    cursor.execute("""
        INSERT INTO complaint_image_analyses (
            complaint_id, tracking_id, image_path, status, verification_status
        ) VALUES (?, ?, ?, 'pending', 'Pending')
        ON CONFLICT(complaint_id) DO NOTHING
    """, (complaint_id, tracking_id, photo_filename))
    connection.commit()

    existing = cursor.execute("""
        SELECT status FROM complaint_image_analyses WHERE complaint_id = ?
    """, (complaint_id,)).fetchone()
    if existing and existing['status'] == 'completed':
        return

    cursor.execute("""
        DELETE FROM complaint_image_analysis_claims
        WHERE complaint_id = ? AND claimed_at < datetime('now', '-15 minutes')
    """, (complaint_id,))
    cursor.execute("""
        INSERT OR IGNORE INTO complaint_image_analysis_claims (complaint_id)
        VALUES (?)
    """, (complaint_id,))
    if cursor.rowcount != 1:
        connection.commit()
        return
    connection.commit()

    image_path = os.path.join(app.config['UPLOAD_FOLDER'], photo_filename)
    try:
        result = analyze_complaint_image(
            image_path, title, description, category, tracking_id=tracking_id
        )
        cursor.execute("""
            UPDATE complaint_image_analyses
            SET image_path = ?, status = ?, detected_issue = ?, damage_type = ?,
                affected_infrastructure = ?, severity = ?, safety_risks = ?,
                image_quality = ?, recommended_action = ?, explanation = ?,
                confidence = ?, description_match = ?, mismatch_detected = ?,
                verification_status = ?, model_name = ?, error_message = ?,
                analyzed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
            WHERE complaint_id = ? AND tracking_id = ?
        """, (
            photo_filename, result['status'], result.get('detected_issue'),
            result.get('damage_type'), result.get('affected_infrastructure'),
            result.get('severity'), result.get('safety_risks'),
            result.get('image_quality'), result.get('recommended_action'),
            result.get('explanation'), result.get('confidence'),
            result.get('description_match'), result.get('mismatch_detected', 0),
            result.get('verification_status', 'Pending'), result.get('model_name'),
            result.get('error_message'), complaint_id, tracking_id
        ))
        connection.commit()
    finally:
        cursor.execute(
            "DELETE FROM complaint_image_analysis_claims WHERE complaint_id = ?",
            (complaint_id,)
        )
        connection.commit()


def valid_person_name(value):
    if not value or len(value) > 100 or value[0] in " '-." or value[-1] in " '-.":
        return False

    letter_count = 0
    previous_separator = False
    previous_character_is_letter = False
    for character in value:
        category = unicodedata.category(character)
        if category.startswith('L'):
            letter_count += 1
            previous_separator = False
            previous_character_is_letter = True
        elif category.startswith('M'):
            if not previous_character_is_letter:
                return False
        elif character in " '-.":
            if previous_separator:
                return False
            previous_separator = True
            previous_character_is_letter = False
        else:
            return False

    return letter_count >= 2


def valid_account_email(value):
    return bool(
        value
        and len(value) <= 254
        and re.fullmatch(
            r'^[A-Za-z0-9.!#$%&\'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$',
            value,
        )
    )






def save_officer_upload(upload, prefix, allowed_extensions):
    if not upload or not upload.filename:
        return None

    original_filename = upload.filename
    extension = os.path.splitext(original_filename)[1].lower()
    if extension not in allowed_extensions:
        raise ValueError('Upload type is not permitted.')

    content = upload.stream.read(OFFICER_UPLOAD_MAX_BYTES + 1)
    if len(content) > OFFICER_UPLOAD_MAX_BYTES:
        raise ValueError('Upload must be 10 MB or smaller.')

    if extension == '.pdf':
        if not content.startswith(b'%PDF-'):
            raise ValueError('The uploaded PDF is invalid.')
        content_type = 'application/pdf'
        stored_extension = '.pdf'
    else:
        content_type, stored_extension = detect_offline_image(content)
        if not content_type:
            raise ValueError('The uploaded image is invalid.')
        if extension == '.jpeg' and stored_extension == '.jpg':
            stored_extension = '.jpg'
        elif extension != stored_extension:
            raise ValueError('The uploaded image extension does not match its contents.')

    stored_filename = f"{prefix}_{uuid.uuid4().hex}{stored_extension}"
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    destination = os.path.join(app.config['UPLOAD_FOLDER'], stored_filename)
    with open(destination, 'xb') as stored_file:
        stored_file.write(content)

    return {
        'original_filename': original_filename,
        'stored_filename': stored_filename,
        'content_type': content_type,
        'file_size': len(content),
        'url': url_for('static', filename=f"uploads/{stored_filename}"),
    }


def cleanup_officer_upload(stored_filename):
    if stored_filename:
        cleanup_upload(os.path.join(app.config['UPLOAD_FOLDER'], stored_filename))


def budget_form_values():
    values = {
        'financial_year': request.form.get('financial_year', '').strip(),
        'project_name': request.form.get('project_name', '').strip(),
        'description': request.form.get('description', '').strip(),
        'category': request.form.get('category', '').strip(),
    }
    allocated_amount = request.form.get('allocated_amount', type=float)
    expenditure_amount = request.form.get('expenditure_amount', type=float)

    if not re.fullmatch(r'\d{4}-\d{2}', values['financial_year']):
        raise ValueError('Enter a valid financial year in YYYY-YY format.')
    if not 3 <= len(values['project_name']) <= 150:
        raise ValueError('Project name must be between 3 and 150 characters.')
    if not 10 <= len(values['description']) <= 3000:
        raise ValueError('Description must be between 10 and 3,000 characters.')
    if values['category'] not in BUDGET_CATEGORIES:
        raise ValueError('Select a valid development category.')
    if allocated_amount is None or allocated_amount <= 0 or allocated_amount > 1000000000:
        raise ValueError('Allocated amount must be greater than zero.')
    if (
        expenditure_amount is None
        or expenditure_amount < 0
        or expenditure_amount > allocated_amount
    ):
        raise ValueError('Expenditure must be between zero and the allocated amount.')

    return {
        **values,
        'allocated_amount': allocated_amount,
        'expenditure_amount': expenditure_amount,
        'remaining_balance': allocated_amount - expenditure_amount,
    }


def scheme_form_values():
    values = {
        'scheme_name': request.form.get('scheme_name', '').strip(),
        'category': request.form.get('category', '').strip(),
        'department_name': request.form.get('department_name', '').strip(),
        'description': request.form.get('description', '').strip(),
        'eligibility_criteria': request.form.get('eligibility_criteria', '').strip(),
        'benefits': request.form.get('benefits', '').strip(),
        'required_documents': request.form.get('required_documents', '').strip(),
        'application_procedure': request.form.get('application_procedure', '').strip(),
        'official_url': request.form.get('official_url', '').strip(),
    }
    if not 3 <= len(values['scheme_name']) <= 150:
        raise ValueError('Scheme name must be between 3 and 150 characters.')
    if values['category'] not in SCHEME_CATEGORIES:
        raise ValueError('Select a valid scheme category.')
    if not 3 <= len(values['department_name']) <= 150:
        raise ValueError('Department name must be between 3 and 150 characters.')
    for field_name, field_label, minimum in (
        ('description', 'Description', 10),
        ('eligibility_criteria', 'Eligibility criteria', 10),
        ('benefits', 'Benefits', 10),
        ('required_documents', 'Required documents', 5),
        ('application_procedure', 'Application procedure', 10),
    ):
        if not minimum <= len(values[field_name]) <= 3000:
            raise ValueError(f'{field_label} must be between {minimum} and 3,000 characters.')
    if not valid_external_url(values['official_url']):
        raise ValueError('Enter a valid official HTTP(S) application URL.')
    return values




def complaint_tracking_url(tracking_id):
    tracking_path = url_for('track_complaint_public', tracking_id=tracking_id)
    base_url = resolve_public_base_url()
    if not base_url and Config.MAIL_ENABLED:
        raise ValueError('A public base URL (PUBLIC_BASE_URL or APPLICATION_BASE_URL) must be configured before email can be enabled.')
    base_url = base_url or request.url_root.rstrip('/')
    parsed = urlsplit(base_url)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError('APPLICATION_BASE_URL must be an absolute HTTP(S) URL.')
    return f"{base_url.rstrip('/')}{tracking_path}"


def smartgram_external_url(endpoint, **values):
    base_url = resolve_public_base_url()
    if not base_url:
        raise ValueError(
            'A public base URL (PUBLIC_BASE_URL or APPLICATION_BASE_URL) must be configured to generate external reset links.'
        )
    parsed = urlsplit(base_url)
    adapter = app.url_map.bind(
        server_name=parsed.netloc,
        url_scheme=parsed.scheme,
        script_name=parsed.path.rstrip('/'),
    )
    return adapter.build(endpoint, values=values, force_external=True)


def configured_mail_settings():
    return {
        'MAIL_SERVER': Config.MAIL_SERVER,
        'MAIL_PORT': Config.MAIL_PORT,
        'MAIL_USE_TLS': Config.MAIL_USE_TLS,
        'MAIL_USE_SSL': Config.MAIL_USE_SSL,
        'MAIL_USERNAME': Config.MAIL_USERNAME,
        'MAIL_PASSWORD': Config.MAIL_PASSWORD,
        'MAIL_DEFAULT_SENDER': Config.MAIL_DEFAULT_SENDER,
        'MAIL_ENABLED': Config.MAIL_ENABLED,
        'MAIL_TIMEOUT': Config.MAIL_TIMEOUT,
    }


def queue_email_notification(event_key, event_type, recipient, *, title, description,
                             related_type=None, related_id=None, status=None,
                             reason=None, link=None, preference=None):
    """Best-effort email dispatch, always called after the related DB commit."""
    if not recipient:
        return 'SKIPPED'
    if isinstance(recipient, (dict, sqlite3.Row)):
        recipient_user_id = recipient['id'] if 'id' in recipient.keys() else None
        recipient_name = recipient['name'] if 'name' in recipient.keys() else None
        recipient_email = recipient['email'] if 'email' in recipient.keys() else None
        recipient_lang = recipient['preferred_language'] if 'preferred_language' in recipient.keys() else None
    else:
        recipient_email = str(recipient)
        user = g.db.execute('SELECT id, name, preferred_language FROM users WHERE LOWER(email) = LOWER(?)', (recipient_email,)).fetchone()
        recipient_user_id = user['id'] if user else None
        recipient_name = user['name'] if user else None
        recipient_lang = user['preferred_language'] if user else None
    return notification_service.dispatch_email(
        g.db, configured_mail_settings(), event_key=event_key, event_type=event_type,
        recipient_email=recipient_email, recipient_user_id=recipient_user_id,
        recipient_name=recipient_name, related_type=related_type, related_id=related_id,
        title=title, description=description, status=status, reason=reason,
        link=link, support_email=Config.MAIL_DEFAULT_SENDER, preference=preference,
        lang=recipient_lang,
    )


def notify_administrators(event_key, event_type, *, title, description, related_type=None,
                          related_id=None, status=None, reason=None, link=None):
    recipients = g.db.execute("SELECT id, name, email FROM users WHERE role = 'admin' AND account_status = 'active'").fetchall()
    for admin in recipients:
        queue_email_notification(
            f'{event_key}:admin:{admin["id"]}', event_type, admin, title=title,
            description=description, related_type=related_type, related_id=related_id,
            status=status, reason=reason, link=link,
        )


def notify_panchayat_citizens(event_key, event_type, panchayat_id, *, title, description,
                              related_type=None, related_id=None, preference='scheme_updates', link=None):
    recipients = g.db.execute("""
        SELECT u.id, u.name, u.email FROM users u
        WHERE u.role = 'citizen' AND u.panchayat_id = ? AND u.account_status = 'active'
          AND email IS NOT NULL AND trim(email) != ''
    """, (panchayat_id,)).fetchall()
    for citizen in recipients:
        queue_email_notification(
            f'{event_key}:citizen:{citizen["id"]}', event_type, citizen, title=title,
            description=description, related_type=related_type, related_id=related_id,
            link=link, preference=preference,
        )


def send_complaint_registration_email(notification_id, force=False):
    settings = configured_mail_settings()
    notification = g.db.execute(
        "SELECT complaint_id, recipient_email FROM complaint_email_notifications WHERE id = ?",
        (notification_id,)
    ).fetchone()
    if not notification:
        return 'MISSING'
    tracking_id = g.db.execute(
        "SELECT tracking_id FROM complaints WHERE id = ?",
        (notification['complaint_id'],)
    ).fetchone()['tracking_id']
    try:
        tracking_url = (
            complaint_tracking_url(tracking_id)
            if Config.MAIL_ENABLED and notification['recipient_email']
            else ''
        )
        return email_service.attempt_complaint_notification(
            g.db, notification_id, tracking_url, settings, force=force
        )
    except Exception as error:
        error_message = email_service.smtp_error_message(error)
        g.db.execute("""
            UPDATE complaint_email_notifications
            SET delivery_status = 'FAILED',
                error_message = ?, claim_token = NULL, claimed_at = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND delivery_status != 'SENT'
        """, (
            error_message,
            notification_id,
        ))
        g.db.commit()
        app.logger.warning(
            "Complaint email submission failed for notification %s: %s",
            notification_id,
            error_message,
        )
        return 'FAILED'


def send_duplicate_report_decision_email(notification_id):
    notification = g.db.execute("""
        SELECT n.*, r.officer_remark, duplicate.tracking_id,
               original.tracking_id AS original_tracking_id
        FROM duplicate_report_email_notifications n
        JOIN duplicate_reports r ON r.id = n.report_id
        JOIN complaints duplicate ON duplicate.id = r.duplicate_complaint_id
        JOIN complaints original ON original.id = r.original_complaint_id
        WHERE n.id = ?
    """, (notification_id,)).fetchone()
    if not notification:
        return 'MISSING'
    if notification['delivery_status'] != 'PENDING':
        return notification['delivery_status']

    error_message = None
    if not email_service.valid_email_address(notification['recipient_email']):
        status = 'FAILED'
        error_message = 'No valid registered email address is available.'
    elif not Config.MAIL_ENABLED:
        status = 'PENDING'
        error_message = 'Email notifications are disabled by configuration.'
    else:
        subject, plain_text, html_body = email_service.duplicate_decision_email_content(
            notification['notification_type'],
            notification['tracking_id'],
            notification['original_tracking_id'],
            notification['officer_remark'] or '',
        )
        try:
            email_service.send_notification_email(
                configured_mail_settings(),
                notification['recipient_email'],
                subject,
                plain_text,
                html_body,
            )
        except Exception as error:
            status = 'FAILED'
            error_message = email_service.smtp_error_message(error)
            app.logger.warning(
                "Duplicate decision email failed for notification %s: %s",
                notification_id,
                error_message,
            )
        else:
            status = 'SENT'

    g.db.execute("""
        UPDATE duplicate_report_email_notifications
        SET delivery_status = ?, error_message = ?,
            sent_at = CASE WHEN ? = 'SENT' THEN CURRENT_TIMESTAMP ELSE NULL END
        WHERE id = ? AND delivery_status = 'PENDING'
    """, (status, error_message, status, notification_id))
    g.db.commit()
    return status


OFFLINE_SUBCATEGORIES = {
    'Village Problems': {
        'Roads', 'Drinking Water', 'Electricity', 'Drainage', 'Sanitation',
        'Streetlights', 'Water Supply', 'Waste Management', 'Canal / Culvert',
        'Public Toilet', 'Other Village Problems',
    },
    'Health Problems': {
        'PHC / Dispensary Services', 'Medicine & Supplies',
        'Doctor / Staff Availability', 'Sanitation & Vector Control',
        'Other Health Problems',
    },
}
OFFLINE_STATUS_TRANSITIONS = {
    'Pending': {'Assigned', 'In Progress', 'Rejected'},
    'Assigned': {'In Progress', 'Rejected'},
    'In Progress': {'Resolved', 'Rejected'},
    'Resolved': set(),
    'Rejected': set()
}
WEBSITE_FEEDBACK_MODULES = (
    'Overall Website', 'Village Problems',
    'Government Schemes', 'Budget Transparency', 'Development Work', 'Other'
)
WEBSITE_FEEDBACK_CATEGORIES = (
    'Suggestion', 'Website Issue', 'Service Improvement', 'General Feedback'
)
WEBSITE_FEEDBACK_STATUSES = ('Pending', 'Under Review', 'Resolved')
MAX_FEEDBACK_ATTACHMENT_BYTES = 10 * 1024 * 1024
OFFICER_UPLOAD_MAX_BYTES = 10 * 1024 * 1024
budget_bill_payment_types = ('Cash', 'UPI', 'NEFT', 'RTGS', 'Cheque')
budget_bill_statuses = ('Submitted', 'Under Review', 'Needs Correction', 'Verified', 'Rejected')
BUDGET_CATEGORIES = (
    'Roads & Infrastructure', 'Water Supply', 'Sanitation', 'Education',
    'Health', 'Agriculture', 'Social Welfare', 'Other'
)
SCHEME_CATEGORIES = (
    'Agriculture', 'Housing', 'Health & Insurance', 'Social Security',
    'Sanitation & Drinking Water', 'Women & Child', 'Education',
    'Employment', 'Other'
)

def offline_json(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    return response

def offline_authorization(roles):
    if not g.user:
        return offline_json({'error': 'Authentication required.'}, 401)
    if g.user['role'] not in roles:
        return offline_json({'error': 'This offline operation is not permitted for your role.'}, 403)
    return None

def offline_uuid(value):
    if not isinstance(value, str) or len(value) != 36:
        return None
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return None
    canonical = str(parsed)
    return canonical if canonical == value.lower() else None

def offline_created_at(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat()

def offline_request_identity_matches(payload):
    user_id = payload.get('user_id')
    panchayat_id = payload.get('panchayat_id')
    return (
        type(user_id) is int
        and type(panchayat_id) is int
        and user_id == g.user['id']
        and panchayat_id == g.user['panchayat_id']
    )

def offline_payload_hash(payload):
    serialized = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest()

def complaint_offline_version(complaint):
    version_data = {
        key: complaint[key]
        for key in (
            'status', 'urgency', 'officer_action_notes', 'resolution_notes',
            'updated_at', 'assigned_officer_id'
        )
    }
    return hashlib.sha256(
        json.dumps(version_data, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    ).hexdigest()

def parse_offline_coordinate(value, minimum, maximum):
    if value is None or value == '':
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        raise ValueError('Coordinates must be valid numbers.')
    if not math.isfinite(parsed) or parsed < minimum or parsed > maximum:
        raise ValueError('Coordinates are outside the valid range.')
    return parsed

def cleanup_upload(path):
    if not path:
        return
    try:
        os.remove(path)
    except FileNotFoundError:
        pass

def detect_offline_image(data):
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg', '.jpg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png', '.png'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp', '.webp'
    return None, None

# -------------------------------------------------------------
# Auth Decorators
# -------------------------------------------------------------
def login_endpoint_for_request():
    """Select the dedicated sign-in page for the protected URL being requested."""
    if request.path.startswith('/admin/'):
        return 'login_staff'
    if request.path.startswith('/officer/') or request.path.startswith('/district/'):
        return 'login_staff'
    return 'login_citizen'


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not g.user:
            flash("Please sign in to access this page.", "warning")
            return redirect(url_for(login_endpoint_for_request(), next=request.url))
        return f(*args, **kwargs)
    return decorated_function

def role_required(allowed_roles):
    if isinstance(allowed_roles, str):
        allowed_roles = [allowed_roles]
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not g.user:
                flash("Please sign in to continue.", "warning")
                return redirect(url_for(login_endpoint_for_request(), next=request.url))
            if g.user['role'] not in allowed_roles:
                flash("Access denied: You do not have permission for this section.", "danger")
                if g.user['role'] == 'citizen':
                    return redirect(url_for('citizen_dashboard'))
                elif g.user['role'] == 'officer':
                    return redirect(url_for('officer_dashboard'))
                elif g.user['role'] == 'admin':
                    return redirect(url_for('admin_dashboard'))
                elif g.user['role'] == 'district_officer':
                    return redirect(url_for('district_dashboard'))
                return redirect(url_for('index'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def bill_readonly_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not g.user or g.user['role'] not in {'admin', 'district_officer'}:
            flash('Only an Admin or authorized District Officer can view bill records.', 'danger')
            return redirect(url_for(login_endpoint_for_request(), next=request.url))
        return f(*args, **kwargs)
    return decorated_function


def district_bill_verifier_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not g.user or g.user['role'] != 'district_officer':
            abort(403, description='Only an authorized District Officer may make bill verification decisions.')
        return f(*args, **kwargs)
    return decorated_function


def district_officer_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not g.user or not (
            g.user['role'] == 'admin'
            or g.user['role'] == 'district_officer'
        ):
            flash('Only an authorized District Officer or Admin can access this section.', 'danger')
            return redirect(url_for(login_endpoint_for_request(), next=request.url))
        return f(*args, **kwargs)
    return decorated_function


def accountability_status(complaint):
    return complaint['workflow_status'] if 'workflow_status' in complaint.keys() and complaint['workflow_status'] else complaint['status']


def write_complaint_history(complaint_id, actor_id, event_type, previous_status, new_status, details=''):
    g.db.execute("""
        INSERT INTO complaint_history (
            complaint_id, actor_id, event_type, previous_status, new_status, details
        ) VALUES (?, ?, ?, ?, ?, ?)
    """, (complaint_id, actor_id, event_type, previous_status, new_status, details or None))


def save_accountability_photo(upload, prefix):
    if not upload or not upload.filename:
        return None
    extension = os.path.splitext(upload.filename)[1].lower()
    if extension not in {'.jpg', '.jpeg', '.png', '.webp'}:
        raise ValueError('Evidence photo must be a JPG, PNG, or WebP image.')
    content = upload.stream.read(OFFICER_UPLOAD_MAX_BYTES + 1)
    if not content or len(content) > OFFICER_UPLOAD_MAX_BYTES:
        raise ValueError('Evidence photographs must be non-empty and 10 MB or smaller.')
    content_type, detected_extension = detect_offline_image(content)
    if not content_type or (extension == '.jpeg' and detected_extension != '.jpg') or (extension not in {detected_extension, '.jpeg'}):
        raise ValueError('The evidence photograph extension does not match its contents.')
    filename = f'{prefix}_{uuid.uuid4().hex}{detected_extension}'
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    with open(os.path.join(app.config['UPLOAD_FOLDER'], filename), 'xb') as stored_file:
        stored_file.write(content)
    return {'filename': filename, 'content_type': content_type}


def save_accountability_video(upload, prefix):
    if not upload or not upload.filename:
        return None
    extension = os.path.splitext(upload.filename)[1].lower().lstrip('.')
    if extension not in {'mp4', 'mov', 'webm'}:
        raise ValueError('Evidence video must be an MP4, MOV, or WebM file.')
    max_video_bytes = Config.COMPLAINT_VIDEO_MAX_BYTES
    content = upload.stream.read(max_video_bytes + 1)
    if not content:
        raise ValueError('The uploaded video evidence is empty.')
    if len(content) > max_video_bytes:
        raise ValueError(f'Video evidence must be {Config.COMPLAINT_VIDEO_MAX_MB} MB or smaller.')
    content_type = detect_complaint_video(content, extension)
    if not content_type:
        raise ValueError('The uploaded file is not a valid MP4, MOV, or WebM video.')
    filename = f'{prefix}_{uuid.uuid4().hex}.{extension}'
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    with open(os.path.join(app.config['UPLOAD_FOLDER'], filename), 'xb') as stored_file:
        stored_file.write(content)
    return {'filename': filename, 'content_type': content_type}


def save_accountability_document(upload, prefix):
    if not upload or not upload.filename:
        return None
    extension = os.path.splitext(upload.filename)[1].lower()
    if extension not in {'.pdf', '.jpg', '.jpeg', '.png', '.webp'}:
        raise ValueError('Supporting document must be a PDF, JPG, PNG, or WebP file.')
    content = upload.stream.read(OFFICER_UPLOAD_MAX_BYTES + 1)
    if not content or len(content) > OFFICER_UPLOAD_MAX_BYTES:
        raise ValueError('Supporting document must be non-empty and 10 MB or smaller.')
    if extension == '.pdf':
        if not content.startswith(b'%PDF-'):
            raise ValueError('The uploaded PDF document is not valid.')
        content_type = 'application/pdf'
        detected_extension = '.pdf'
    else:
        content_type, detected_extension = detect_offline_image(content)
        if not content_type:
            raise ValueError('The uploaded supporting image is not valid.')
    filename = f'{prefix}_{uuid.uuid4().hex}{detected_extension}'
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    with open(os.path.join(app.config['UPLOAD_FOLDER'], filename), 'xb') as stored_file:
        stored_file.write(content)
    return {'filename': filename, 'content_type': content_type}


def district_slug(district_name):
    return 'district:' + re.sub(r'[^a-z0-9]+', '-', (district_name or '').lower()).strip('-')


ESCALATION_REASONS = (
    'Problem not actually resolved.',
    'Poor-quality repair.',
    'Officer marked complaint resolved without completing work.',
    'Incorrect or false completion evidence.',
    'Repeated problem after repair.',
    'Officer did not take action.',
)

REPAIR_MATERIAL_SOURCES = (
    'Reused / Recovered',
    'Available GP Stock',
    'New Purchase',
    'Donated / Community',
    'Other',
)


def cleanup_accountability_files(*metas):
    for meta in metas:
        if meta and meta.get('filename'):
            cleanup_upload(os.path.join(app.config['UPLOAD_FOLDER'], meta['filename']))


def parse_repair_materials(form):
    names = form.getlist('material_name[]')
    quantities = form.getlist('material_quantity[]')
    sources = form.getlist('material_source[]')
    costs = form.getlist('material_estimated_cost[]')
    notes = form.getlist('material_suitability_notes[]')

    materials = []
    max_len = max(len(names), len(quantities), len(sources), len(costs), len(notes), 0)
    for idx in range(max_len):
        name = (names[idx] if idx < len(names) else '').strip()
        qty = (quantities[idx] if idx < len(quantities) else '').strip()
        source = (sources[idx] if idx < len(sources) else '').strip() or 'Available GP Stock'
        cost_raw = (costs[idx] if idx < len(costs) else '').strip() or '0'
        note = (notes[idx] if idx < len(notes) else '').strip()
        if not name and not qty:
            continue
        if not name or not qty:
            raise ValueError('Each material entry must include both material name and quantity.')
        if source not in REPAIR_MATERIAL_SOURCES:
            raise ValueError('Select a valid material source.')
        try:
            estimated_cost = round(float(cost_raw), 2)
        except ValueError:
            raise ValueError(f'Enter a valid estimated cost for material "{name}".')
        if estimated_cost < 0:
            raise ValueError(f'Estimated cost for material "{name}" cannot be negative.')
        is_reused = 1 if source in {'Reused / Recovered', 'Available GP Stock'} else 0
        materials.append({
            'material_name': name,
            'quantity': qty,
            'source': source,
            'is_reused': is_reused,
            'estimated_cost': estimated_cost,
            'suitability_notes': note or None,
        })
    return materials


def load_repair_materials_map(complaint_id):
    rows = g.db.execute("""
        SELECT * FROM repair_materials
        WHERE complaint_id = ?
        ORDER BY id ASC
    """, (complaint_id,)).fetchall()
    result = {}
    for row in rows:
        result.setdefault(row['repair_evidence_id'], []).append(row)
    return result


def send_accountability_email(recipient, subject, message):
    return queue_email_notification(
        f'accountability:{uuid.uuid4().hex}', 'COMPLAINT_STATUS_UPDATED', recipient,
        title=subject.replace('SmartGram ', '').replace('Complaint ', ''),
        description=message, related_type='complaint',
    )

def get_guest_citizen():
    cursor = g.db.cursor()
    cursor.execute("SELECT * FROM users WHERE email = 'guest@smartgram.local'")
    guest = cursor.fetchone()
    if guest:
        return guest

    cursor.execute("""
        INSERT INTO users (name, email, password_hash, role, phone, panchayat_id)
        VALUES ('Guest Citizen', 'guest@smartgram.local', ?, 'citizen', NULL, NULL)
    """, (generate_password_hash(secrets.token_urlsafe(32)),))
    g.db.commit()
    cursor.execute("SELECT * FROM users WHERE email = 'guest@smartgram.local'")
    return cursor.fetchone()



# -------------------------------------------------------------
# Public Routes
# -------------------------------------------------------------
@app.route('/')
def index():
    cursor = g.db.cursor()
    # Stats
    cursor.execute("SELECT COUNT(*) FROM complaints WHERE status != 'DUPLICATE'")
    total_complaints = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Resolved'")
    resolved_complaints = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM development_projects")
    total_projects = cursor.fetchone()[0]

    cursor.execute("SELECT SUM(sanctioned_amount), SUM(expenditure_amount) FROM development_projects")
    budget_stats = cursor.fetchone()
    total_budget_val = budget_stats[0] or 0.0
    spent_budget_val = budget_stats[1] or 0.0

    # Recent resolved complaints
    cursor.execute("""
        SELECT c.*, p.name as panchayat_name
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        WHERE c.status = 'Resolved'
        ORDER BY c.updated_at DESC
        LIMIT 4
    """)
    recent_resolved = cursor.fetchall()

    # Recent published notices
    today_iso = date.today().isoformat()
    latest_notices = cursor.execute("""
        SELECT * FROM portal_notices
        WHERE is_published = 1
          AND publish_date <= ?
          AND (expiry_date IS NULL OR expiry_date = '' OR expiry_date >= ?)
        ORDER BY publish_date DESC, id DESC
        LIMIT 5
    """, (today_iso, today_iso)).fetchall()

    return render_template(
        'index.html',
        total_complaints=total_complaints,
        resolved_complaints=resolved_complaints,
        resolution_rate=int((resolved_complaints / total_complaints * 100)) if total_complaints else 0,
        total_projects=total_projects,
        total_budget_val=total_budget_val,
        spent_budget_val=spent_budget_val,
        recent_resolved=recent_resolved,
        latest_notices=latest_notices,
    )


@app.route('/about')
def about_page():
    return render_template('about.html')


@app.route('/notices')
def notice_board():
    today_iso = date.today().isoformat()
    category = request.args.get('category', '').strip()
    conditions = [
        'is_published = 1',
        'publish_date <= ?',
        "(expiry_date IS NULL OR expiry_date = '' OR expiry_date >= ?)",
    ]
    params = [today_iso, today_iso]
    if category in {'Announcement', 'Scheme', 'Development', 'General'}:
        conditions.append('category = ?')
        params.append(category)
    notices = g.db.execute(f"""
        SELECT * FROM portal_notices
        WHERE {' AND '.join(conditions)}
        ORDER BY publish_date DESC, id DESC
    """, params).fetchall()
    return render_template('notices.html', notices=notices, selected_category=category)


@app.route('/notices/<int:notice_id>/attachment')
def notice_attachment(notice_id):
    notice = g.db.execute(
        'SELECT attachment_filename, attachment_stored_filename, attachment_content_type, is_published FROM portal_notices WHERE id = ?',
        (notice_id,),
    ).fetchone()
    if not notice or not notice['attachment_stored_filename']:
        abort(404)
    if not notice['is_published'] and not (g.user and g.user['role'] == 'admin'):
        abort(404)
    path = os.path.join(app.config['UPLOAD_FOLDER'], notice['attachment_stored_filename'])
    if not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        mimetype=notice['attachment_content_type'] or 'application/octet-stream',
        as_attachment=request.args.get('download') == '1',
        download_name=notice['attachment_filename'] or notice['attachment_stored_filename'],
    )


@app.route('/contact')
def contact_page():
    return render_template('contact.html')


@app.route('/sitemap')
def sitemap_page():
    return render_template('sitemap.html', policy_slugs=list(DEFAULT_PORTAL_POLICIES.keys()))


@app.route('/policies/<string:slug>')
def policy_page(slug):
    policy = _get_portal_policy(slug)
    if not policy:
        abort(404)
    return render_template('policy.html', policy=policy, all_policies=DEFAULT_PORTAL_POLICIES)


@app.route('/admin/notices', methods=['GET', 'POST'])
@role_required('admin')
def admin_notices():
    if request.method == 'POST':
        action = request.form.get('action', 'create').strip()
        if action == 'delete':
            notice_id = request.form.get('notice_id', type=int)
            g.db.execute('DELETE FROM portal_notices WHERE id = ?', (notice_id,))
            g.db.commit()
            flash('Notice removed successfully.', 'info')
            return redirect(url_for('admin_notices'))
        if action == 'toggle':
            notice_id = request.form.get('notice_id', type=int)
            g.db.execute(
                'UPDATE portal_notices SET is_published = CASE WHEN is_published = 1 THEN 0 ELSE 1 END, updated_at = CURRENT_TIMESTAMP WHERE id = ?',
                (notice_id,),
            )
            g.db.commit()
            flash('Notice publication status updated.', 'success')
            return redirect(url_for('admin_notices'))

        title = request.form.get('title', '').strip()
        title_kn = request.form.get('title_kn', '').strip() or None
        description = request.form.get('description', '').strip()
        description_kn = request.form.get('description_kn', '').strip() or None
        category = request.form.get('category', 'Announcement').strip()
        publish_date = request.form.get('publish_date', '').strip() or date.today().isoformat()
        expiry_date = request.form.get('expiry_date', '').strip() or None
        if category not in {'Announcement', 'Scheme', 'Development', 'General'}:
            category = 'Announcement'
        if not title or not description:
            flash('Notice title and description are required.', 'warning')
            return redirect(url_for('admin_notices'))

        attachment_meta = None
        upload = request.files.get('attachment')
        if upload and upload.filename:
            try:
                attachment_meta = save_officer_upload(upload, 'portal_notice', {'.pdf', '.jpg', '.jpeg', '.png', '.webp'})
            except ValueError as error:
                flash(str(error), 'danger')
                return redirect(url_for('admin_notices'))

        notice_id = request.form.get('notice_id', type=int)
        if action == 'update' and notice_id:
            if attachment_meta:
                g.db.execute("""
                    UPDATE portal_notices
                    SET title = ?, title_kn = ?, description = ?, description_kn = ?,
                        category = ?, publish_date = ?, expiry_date = ?,
                        attachment_filename = ?, attachment_stored_filename = ?, attachment_content_type = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (
                    title, title_kn, description, description_kn,
                    category, publish_date, expiry_date,
                    attachment_meta['original_filename'], attachment_meta['stored_filename'], attachment_meta['content_type'],
                    notice_id,
                ))
            else:
                g.db.execute("""
                    UPDATE portal_notices
                    SET title = ?, title_kn = ?, description = ?, description_kn = ?,
                        category = ?, publish_date = ?, expiry_date = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (title, title_kn, description, description_kn, category, publish_date, expiry_date, notice_id))
            flash('Notice updated successfully.', 'success')
        else:
            g.db.execute("""
                INSERT INTO portal_notices (
                    title, title_kn, description, description_kn, category,
                    publish_date, expiry_date, attachment_filename,
                    attachment_stored_filename, attachment_content_type,
                    is_published, created_by_admin_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """, (
                title, title_kn, description, description_kn, category,
                publish_date, expiry_date,
                attachment_meta['original_filename'] if attachment_meta else None,
                attachment_meta['stored_filename'] if attachment_meta else None,
                attachment_meta['content_type'] if attachment_meta else None,
                g.user['id'],
            ))
            flash('Notice published to the Notice Board.', 'success')
        g.db.commit()
        return redirect(url_for('admin_notices'))

    notices = g.db.execute(
        'SELECT * FROM portal_notices ORDER BY publish_date DESC, id DESC'
    ).fetchall()
    return render_template('admin/notices.html', notices=notices, today_iso=date.today().isoformat())


@app.route('/admin/portal-settings', methods=['GET', 'POST'])
@role_required('admin')
def admin_portal_settings():
    if request.method == 'POST':
        mode = request.form.get('mode', 'settings').strip()
        if mode == 'policy':
            slug = request.form.get('slug', '').strip()
            if slug not in DEFAULT_PORTAL_POLICIES:
                abort(404)
            title_en = request.form.get('title_en', '').strip() or DEFAULT_PORTAL_POLICIES[slug][0]
            title_kn = request.form.get('title_kn', '').strip() or DEFAULT_PORTAL_POLICIES[slug][1]
            content_en = request.form.get('content_en', '').strip()
            content_kn = request.form.get('content_kn', '').strip()
            version = request.form.get('version', '1.0').strip() or '1.0'
            g.db.execute("""
                INSERT INTO portal_policies (slug, title_en, title_kn, content_en, content_kn, version, updated_by_admin_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(slug) DO UPDATE SET
                    title_en = excluded.title_en,
                    title_kn = excluded.title_kn,
                    content_en = excluded.content_en,
                    content_kn = excluded.content_kn,
                    version = excluded.version,
                    updated_by_admin_id = excluded.updated_by_admin_id,
                    updated_at = CURRENT_TIMESTAMP
            """, (slug, title_en, title_kn, content_en, content_kn, version, g.user['id']))
            g.db.commit()
            flash('Policy updated successfully.', 'success')
        else:
            for key in DEFAULT_PORTAL_SETTINGS:
                val_en = request.form.get(f'{key}_en', '').strip()
                val_kn = request.form.get(f'{key}_kn', '').strip()
                if key == 'last_updated' and not val_en:
                    val_en = date.today().isoformat()
                if key == 'last_updated' and not val_kn:
                    val_kn = val_en
                g.db.execute("""
                    INSERT INTO portal_settings (setting_key, value_en, value_kn, updated_by_admin_id, updated_at)
                    VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(setting_key) DO UPDATE SET
                        value_en = excluded.value_en,
                        value_kn = excluded.value_kn,
                        updated_by_admin_id = excluded.updated_by_admin_id,
                        updated_at = CURRENT_TIMESTAMP
                """, (key, val_en, val_kn, g.user['id']))
            g.db.commit()
            flash('Portal settings updated successfully.', 'success')
        return redirect(url_for('admin_portal_settings'))

    policies = [_get_portal_policy(slug) for slug in DEFAULT_PORTAL_POLICIES]
    return render_template('admin/portal_settings.html', settings=_get_portal_settings_dict(), policies=policies)

@app.route('/track', methods=['GET', 'POST'])
def track_complaint_public():
    complaint = None
    logs = []
    tracking_id = request.args.get('tracking_id') or request.form.get('tracking_id', '').strip()
    if tracking_id:
        cursor = g.db.cursor()
        cursor.execute("""
            SELECT c.*, p.name as panchayat_name, p.district as panchayat_district,
                   u.name as citizen_name, off.name as officer_name,
                   original.tracking_id AS duplicate_original_tracking_id
            FROM complaints c
            JOIN panchayats p ON c.panchayat_id = p.id
            JOIN users u ON c.citizen_id = u.id
            LEFT JOIN users off ON c.assigned_officer_id = off.id
            LEFT JOIN complaints original ON original.id = c.duplicate_of_complaint_id
            WHERE c.tracking_id = ?
        """, (tracking_id,))
        complaint = cursor.fetchone()

        if complaint:
            cursor.execute("""
                SELECT cl.*, u.name as action_by_name, u.role as action_by_role
                FROM complaint_logs cl
                JOIN users u ON cl.action_by_user_id = u.id
                WHERE cl.complaint_id = ?
                ORDER BY cl.created_at ASC
            """, (complaint['id'],))
            logs = cursor.fetchall()
        else:
            flash(f"No grievance found with Tracking ID '{tracking_id}'. Please check and try again.", "warning")

    return render_template('track_public.html', complaint=complaint, logs=logs, tracking_id=tracking_id)

@app.route('/map')
def public_map():
    cursor = g.db.cursor()
    panchayat_id = request.args.get('panchayat_id', type=int)
    category = request.args.get('category', '')
    status = request.args.get('status', '')

    query = """
        SELECT c.*, p.name as panchayat_name
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        WHERE c.status != 'DUPLICATE'
          AND c.latitude IS NOT NULL AND c.longitude IS NOT NULL
    """
    params = []
    if panchayat_id:
        query += " AND c.panchayat_id = ?"
        params.append(panchayat_id)
    if category:
        query += " AND c.category = ?"
        params.append(category)
    if status:
        query += " AND c.status = ?"
        params.append(status)

    cursor.execute(query, params)
    complaints = cursor.fetchall()

    return render_template(
        'map.html',
        complaints=complaints,
        selected_panchayat_id=panchayat_id,
        selected_category=category,
        selected_status=status
    )

@app.route('/budget')
def public_budget():
    cursor = g.db.cursor()
    panchayat_id = (
        g.user['panchayat_id']
        if g.user and g.user['role'] == 'citizen'
        else request.args.get('panchayat_id', type=int)
    )
    search_q = request.args.get('q', '').strip()
    
    if panchayat_id:
        query = """
            SELECT p.*,
                   (SELECT COUNT(*) FROM development_projects dp WHERE dp.panchayat_id = p.id) as project_count,
                   (SELECT SUM(sanctioned_amount) FROM development_projects dp WHERE dp.panchayat_id = p.id) as actual_sanctioned,
                   (SELECT SUM(expenditure_amount) FROM development_projects dp WHERE dp.panchayat_id = p.id) as actual_expenditure
            FROM panchayats p
            WHERE p.id = ?
        """
        cursor.execute(query, (panchayat_id,))
        panchayats_summary = cursor.fetchall()
    elif search_q:
        query = """
            SELECT p.*,
                   (SELECT COUNT(*) FROM development_projects dp WHERE dp.panchayat_id = p.id) as project_count,
                   (SELECT SUM(sanctioned_amount) FROM development_projects dp WHERE dp.panchayat_id = p.id) as actual_sanctioned,
                   (SELECT SUM(expenditure_amount) FROM development_projects dp WHERE dp.panchayat_id = p.id) as actual_expenditure
            FROM panchayats p
            WHERE p.name LIKE ? OR p.code LIKE ? OR p.district LIKE ?
            ORDER BY p.name ASC
            LIMIT 20
        """
        cursor.execute(query, (f"%{search_q}%", f"%{search_q}%", f"%{search_q}%"))
        panchayats_summary = cursor.fetchall()
    else:
        query = """
            SELECT p.*,
                   COUNT(dp.id) as project_count,
                   COALESCE(SUM(dp.sanctioned_amount), 0) as actual_sanctioned,
                   COALESCE(SUM(dp.expenditure_amount), 0) as actual_expenditure
            FROM panchayats p
            JOIN development_projects dp ON dp.panchayat_id = p.id
            GROUP BY p.id
            ORDER BY project_count DESC, actual_sanctioned DESC
            LIMIT 15
        """
        cursor.execute(query)
        panchayats_summary = cursor.fetchall()
        if not panchayats_summary:
            cursor.execute("SELECT *, 0 as project_count, 0 as actual_sanctioned, 0 as actual_expenditure FROM panchayats WHERE state='Karnataka' ORDER BY name ASC LIMIT 10")
            panchayats_summary = cursor.fetchall()

    # Get project records
    proj_query = """
        SELECT dp.*, p.name as panchayat_name
        FROM development_projects dp
        JOIN panchayats p ON dp.panchayat_id = p.id
    """
    params = []
    if panchayat_id:
        proj_query += " WHERE dp.panchayat_id = ?"
        params.append(panchayat_id)
    proj_query += " ORDER BY dp.progress_percent DESC"
    
    cursor.execute(proj_query, params)
    projects = cursor.fetchall()

    # Category aggregates for Chart.js
    chart_query = """
        SELECT category, SUM(sanctioned_amount) as total_sanctioned, SUM(expenditure_amount) as total_spent
        FROM development_projects
    """
    if panchayat_id:
        chart_query += " WHERE panchayat_id = ?"
    chart_query += " GROUP BY category"
    cursor.execute(chart_query, params)
    category_breakdown = cursor.fetchall()

    published_budget_records = []
    budget_documents = {}
    verified_budget_bills = []
    if panchayat_id:
        published_budget_records = cursor.execute("""
            SELECT br.*, p.name AS panchayat_name, u.name AS officer_name
            FROM budget_records br
            JOIN panchayats p ON p.id = br.panchayat_id
            JOIN users u ON u.id = br.created_by_officer_id
            WHERE br.panchayat_id = ? AND br.is_published = 1
            ORDER BY br.financial_year DESC, br.updated_at DESC
        """, (panchayat_id,)).fetchall()
        for record in published_budget_records:
            budget_documents[record['id']] = cursor.execute("""
                SELECT * FROM budget_documents
                WHERE budget_record_id = ?
                ORDER BY created_at DESC
            """, (record['id'],)).fetchall()
        verified_budget_bills = cursor.execute("""
            SELECT b.id, b.bill_number, b.project_name, b.vendor_name,
                   b.transaction_date, b.payment_type, b.transaction_amount,
                   b.status, p.name AS panchayat_name
            FROM budget_bill_submissions b
            JOIN panchayats p ON p.id = b.panchayat_id
            WHERE b.panchayat_id = ? AND b.status = 'Verified'
            ORDER BY b.transaction_date DESC, b.id DESC
        """, (panchayat_id,)).fetchall()
    else:
        verified_budget_bills = cursor.execute("""
            SELECT b.id, b.bill_number, b.project_name, b.vendor_name,
                   b.transaction_date, b.payment_type, b.transaction_amount,
                   b.status, p.name AS panchayat_name
            FROM budget_bill_submissions b
            JOIN panchayats p ON p.id = b.panchayat_id
            WHERE b.status = 'Verified'
            ORDER BY b.transaction_date DESC, b.id DESC LIMIT 100
        """).fetchall()

    return render_template(
        'budget.html',
        panchayats_summary=panchayats_summary,
        projects=projects,
        category_breakdown=category_breakdown,
        published_budget_records=published_budget_records,
        budget_documents=budget_documents,
        verified_budget_bills=verified_budget_bills,
        selected_panchayat_id=panchayat_id,
        search_q=search_q
    )

@app.route('/schemes')
def public_schemes():
    cursor = g.db.cursor()
    category = request.args.get('category', '')
    query = "SELECT * FROM government_schemes WHERE is_published = 1"
    params = []
    if category:
        query += " AND category = ?"
        params.append(category)
    query += " ORDER BY scheme_name ASC"
    cursor.execute(query, params)
    schemes = cursor.fetchall()

    cursor.execute("""
        SELECT DISTINCT category FROM government_schemes
        WHERE is_published = 1
        ORDER BY category ASC
    """)
    categories = [r[0] for r in cursor.fetchall()]

    return render_template('schemes.html', schemes=schemes, categories=categories, selected_category=category)


@app.route('/schemes/<int:scheme_id>/apply', methods=['POST'])
@role_required('citizen')
def apply_for_scheme(scheme_id):
    scheme = g.db.execute("""
        SELECT id, panchayat_id, scheme_name FROM government_schemes
        WHERE id = ? AND is_published = 1
    """, (scheme_id,)).fetchone()
    if not scheme:
        abort(404)
    if g.user['panchayat_id'] != scheme['panchayat_id']:
        abort(403)
    note = request.form.get('applicant_note', '').strip()[:1000]
    try:
        cursor = g.db.execute("""
            INSERT INTO scheme_applications (scheme_id, citizen_id, applicant_note)
            VALUES (?, ?, ?)
        """, (scheme_id, g.user['id'], note or None))
        application_id = cursor.lastrowid
        g.db.commit()
    except sqlite3.IntegrityError:
        g.db.rollback()
        flash('You have already submitted an application for this scheme.', 'info')
        return redirect(url_for('public_schemes'))

    queue_email_notification(
        f'scheme-application:{application_id}:submitted', 'SCHEME_APPLICATION_SUBMITTED',
        g.user, title=f'Scheme application submitted: {scheme["scheme_name"]}',
        description='Your application was recorded. The Gram Panchayat will review it and update its status.',
        related_type='scheme_application', related_id=application_id, status='Submitted',
        link=url_for('public_schemes', _external=True),
    )
    notify_administrators(
        f'scheme-application:{application_id}:submitted', 'SCHEME_APPLICATION_SUBMITTED',
        title=f'New scheme application: {scheme["scheme_name"]}',
        description='A citizen submitted an application that requires monitoring.',
        related_type='scheme_application', related_id=application_id, status='Submitted',
    )
    for officer in notification_service.panchayat_officer_recipients(g.db, scheme['panchayat_id']):
        queue_email_notification(
            f'scheme-application:{application_id}:officer:{officer["id"]}',
            'SCHEME_APPLICATION_SUBMITTED', officer,
            title=f'New scheme application: {scheme["scheme_name"]}',
            description='A citizen submitted an application for a scheme assigned to your Gram Panchayat.',
            related_type='scheme_application', related_id=application_id, status='Submitted',
            link=url_for('officer_scheme_applications', _external=True),
        )
    flash('Your scheme application was submitted.', 'success')
    return redirect(url_for('public_schemes'))


@app.route('/officer/scheme-applications', methods=['GET', 'POST'])
@role_required(['officer', 'admin'])
def officer_scheme_applications():
    if request.method == 'POST':
        application_id = request.form.get('application_id', type=int)
        decision = request.form.get('decision', '').strip()
        reason = request.form.get('reason', '').strip()
        if decision not in {'Under Review', 'Approved', 'Rejected'} or (decision == 'Rejected' and not reason):
            abort(400)
        application = g.db.execute("""
            SELECT a.id, a.application_status, a.scheme_id, a.citizen_id, s.scheme_name,
                   s.panchayat_id, c.name AS citizen_name, c.email AS citizen_email
            FROM scheme_applications a JOIN government_schemes s ON s.id = a.scheme_id
            JOIN users c ON c.id = a.citizen_id WHERE a.id = ?
        """, (application_id,)).fetchone()
        if not application:
            abort(404)
        if g.user['role'] == 'officer' and application['panchayat_id'] != g.user['panchayat_id']:
            abort(404)
        g.db.execute("""
            UPDATE scheme_applications SET application_status = ?, decision_note = ?,
                reviewed_by_user_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?
        """, (decision, reason or None, g.user['id'], application_id))
        g.db.commit()
        if application['application_status'] != decision:
            event_type = 'SCHEME_APPLICATION_REJECTED' if decision == 'Rejected' else 'SCHEME_APPLICATION_APPROVED'
            queue_email_notification(
                f'scheme-application:{application_id}:status:{decision}', event_type,
                {'id': application['citizen_id'], 'name': application['citizen_name'], 'email': application['citizen_email']},
                title=f'Scheme application {decision.lower()}: {application["scheme_name"]}',
                description=f'Your application status is now {decision.lower()}.',
                related_type='scheme_application', related_id=application_id,
                status=decision, reason=reason if decision == 'Rejected' else None,
                link=url_for('public_schemes', _external=True),
            )
        return redirect(url_for('officer_scheme_applications'))

    if g.user['role'] == 'admin':
        applications = g.db.execute("""
            SELECT a.*, s.scheme_name, s.panchayat_id, c.name AS citizen_name, c.email AS citizen_email,
                   p.name AS panchayat_name FROM scheme_applications a
            JOIN government_schemes s ON s.id = a.scheme_id JOIN users c ON c.id = a.citizen_id
            JOIN panchayats p ON p.id = s.panchayat_id ORDER BY a.created_at DESC
        """).fetchall()
    else:
        applications = g.db.execute("""
            SELECT a.*, s.scheme_name, s.panchayat_id, c.name AS citizen_name, c.email AS citizen_email,
                   p.name AS panchayat_name FROM scheme_applications a
            JOIN government_schemes s ON s.id = a.scheme_id JOIN users c ON c.id = a.citizen_id
            JOIN panchayats p ON p.id = s.panchayat_id
            WHERE s.panchayat_id = ? ORDER BY a.created_at DESC
        """, (g.user['panchayat_id'],)).fetchall()
    return render_template('officer/scheme_applications.html', applications=applications)

@app.route('/schemes/check', methods=['POST'])
def check_scheme_eligibility():
    data = request.get_json() or {}
    age = int(data.get('age', 25))
    occupation = data.get('occupation', 'Farmer')
    gender = data.get('gender', 'Male')
    annual_income = float(data.get('annual_income', 100000))
    landholding = data.get('landholding', 'Marginal (< 1 hectare)')
    housing = data.get('housing', 'Kutcha')

    cursor = g.db.cursor()
    cursor.execute("SELECT * FROM government_schemes WHERE is_published = 1")
    all_schemes = cursor.fetchall()

    eligible = []
    partially_eligible = []

    for scheme in all_schemes:
        criteria = json.loads(scheme['eligibility_criteria_json'])
        score = 0
        max_score = 0
        reasons = []

        # Age check
        if 'min_age' in criteria and 'max_age' in criteria:
            max_score += 1
            if criteria['min_age'] <= age <= criteria['max_age']:
                score += 1
            else:
                reasons.append(f"Age {age} outside required range ({criteria['min_age']}-{criteria['max_age']})")

        # Occupation check
        if 'occupations' in criteria:
            max_score += 1
            if 'Any' in criteria['occupations'] or occupation in criteria['occupations']:
                score += 1
            else:
                reasons.append(f"Scheme is intended for: {', '.join(criteria['occupations'])}")

        # Income check
        if 'max_income' in criteria:
            max_score += 1
            if annual_income <= criteria['max_income']:
                score += 1
            else:
                reasons.append(f"Annual income ₹{annual_income:,.0f} exceeds limit of ₹{criteria['max_income']:,.0f}")

        # Gender check
        if 'gender' in criteria:
            max_score += 1
            if criteria['gender'].lower() == gender.lower():
                score += 1
            else:
                reasons.append(f"Reserved for {criteria['gender']} applicants")

        # Landholding check
        if 'landholding' in criteria:
            max_score += 1
            if landholding in criteria['landholding']:
                score += 1
            else:
                reasons.append(f"Land criteria: {', '.join(criteria['landholding'])}")

        match_pct = int((score / max_score) * 100) if max_score > 0 else 100

        item = {
            'id': scheme['id'],
            'scheme_name': scheme['scheme_name'],
            'ministry': scheme['ministry'],
            'category': scheme['category'],
            'description': scheme['description'],
            'benefits': scheme['benefits'],
            'documents_required': scheme['documents_required'],
            'apply_url_or_guidance': scheme['apply_url_or_guidance'],
            'official_url': scheme['official_url'],
            'official_url_label': scheme['official_url_label'] or 'Visit Official Website',
            'match_pct': match_pct,
            'reasons': reasons
        }

        if match_pct == 100:
            eligible.append(item)
        elif match_pct >= 50:
            partially_eligible.append(item)

    eligible.sort(key=lambda x: x['match_pct'], reverse=True)
    partially_eligible.sort(key=lambda x: x['match_pct'], reverse=True)

    return jsonify({
        'eligible': eligible,
        'partially_eligible': partially_eligible,
        'total_evaluated': len(all_schemes)
    })

@app.route('/feedback', methods=['GET', 'POST'])
@role_required('citizen')
def website_feedback():
    if request.method == 'POST':
        selected_module = request.form.get('selected_module', '').strip()
        feedback_category = request.form.get('feedback_category', '').strip()
        subject = request.form.get('subject', '').strip()
        detailed_feedback = request.form.get('detailed_feedback', '').strip()
        overall_rating = request.form.get('overall_rating', type=int)
        ease_of_use_rating = request.form.get('ease_of_use_rating', type=int)
        service_satisfaction_rating = request.form.get('service_satisfaction_rating', type=int)

        if selected_module not in WEBSITE_FEEDBACK_MODULES:
            flash("Select a valid SmartGram module.", "warning")
            return redirect(url_for('website_feedback'))
        if feedback_category not in WEBSITE_FEEDBACK_CATEGORIES:
            flash("Select a valid feedback category.", "warning")
            return redirect(url_for('website_feedback'))
        if not 3 <= len(subject) <= 150:
            flash("Subject must be between 3 and 150 characters.", "warning")
            return redirect(url_for('website_feedback'))
        if not 10 <= len(detailed_feedback) <= 3000:
            flash("Detailed feedback must be between 10 and 3,000 characters.", "warning")
            return redirect(url_for('website_feedback'))
        if any(rating is None or rating < 1 or rating > 5 for rating in (
            overall_rating, ease_of_use_rating, service_satisfaction_rating
        )):
            flash("All three ratings must be between 1 and 5 stars.", "warning")
            return redirect(url_for('website_feedback'))

        attachment = request.files.get('attachment')
        attachment_filename = None
        attachment_url = None
        stored_filename = None
        if attachment and attachment.filename:
            original_filename = attachment.filename
            if '.' not in original_filename:
                flash("The attachment must be a JPG, PNG, or WEBP image.", "warning")
                return redirect(url_for('website_feedback'))
            extension = original_filename.rsplit('.', 1)[1].lower()
            if extension not in {'jpg', 'jpeg', 'png', 'webp'}:
                flash("The attachment must be a JPG, PNG, or WEBP image.", "warning")
                return redirect(url_for('website_feedback'))

            data = attachment.stream.read(MAX_FEEDBACK_ATTACHMENT_BYTES + 1)
            content_type, image_extension = detect_offline_image(data)
            if not data or content_type is None:
                flash("The attachment is not a valid JPG, PNG, or WEBP image.", "warning")
                return redirect(url_for('website_feedback'))
            if len(data) > MAX_FEEDBACK_ATTACHMENT_BYTES:
                flash("The attachment must be 10 MB or smaller.", "warning")
                return redirect(url_for('website_feedback'))

            stored_filename = secure_filename(f"feedback_{uuid.uuid4().hex}{image_extension}")
            stored_path = os.path.join(app.config['UPLOAD_FOLDER'], stored_filename)
            try:
                with open(stored_path, 'wb') as attachment_file:
                    attachment_file.write(data)
            except OSError:
                app.logger.exception("Could not store website feedback attachment.")
                flash("The attachment could not be saved. Please try again.", "danger")
                return redirect(url_for('website_feedback'))

            attachment_filename = original_filename
            attachment_url = url_for('static', filename=f"uploads/{stored_filename}")

        try:
            cursor = g.db.cursor()
            cursor.execute("""
                INSERT INTO website_feedback (
                    citizen_id, selected_module, overall_rating, ease_of_use_rating,
                    service_satisfaction_rating, feedback_category, subject,
                    detailed_feedback, attachment_filename, attachment_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                g.user['id'], selected_module, overall_rating, ease_of_use_rating,
                service_satisfaction_rating, feedback_category, subject,
                detailed_feedback, attachment_filename, attachment_url
            ))
            feedback_id = cursor.lastrowid
            g.db.commit()
        except sqlite3.Error:
            g.db.rollback()
            if stored_filename:
                cleanup_upload(os.path.join(app.config['UPLOAD_FOLDER'], stored_filename))
            app.logger.exception("Could not store website feedback.")
            flash("Your feedback could not be saved. Please try again.", "danger")
            return redirect(url_for('website_feedback'))

        notify_administrators(
            f'feedback:{feedback_id}:submitted', 'FEEDBACK_SUBMITTED',
            title=f'New website feedback: {subject}',
            description=f'A citizen submitted {feedback_category} feedback for {selected_module}.',
            related_type='feedback', related_id=feedback_id,
            link=url_for('feedback_management', _external=True),
        )
        flash("Thank you. Your SmartGram website feedback has been submitted.", "success")
        return redirect(url_for('website_feedback'))

    feedbacks = g.db.execute("""
        SELECT wf.*, u.name AS citizen_name
        FROM website_feedback wf
        JOIN users u ON u.id = wf.citizen_id
        WHERE wf.citizen_id = ?
        ORDER BY wf.created_at DESC
    """, (g.user['id'],)).fetchall()
    return render_template(
        'citizen/feedback.html',
        feedbacks=feedbacks,
        module_options=WEBSITE_FEEDBACK_MODULES,
        category_options=WEBSITE_FEEDBACK_CATEGORIES
    )

@app.route('/feedback/manage')
@role_required(['officer', 'admin'])
def feedback_management():
    feedbacks = g.db.execute("""
        SELECT wf.*, u.name AS citizen_name
        FROM website_feedback wf
        JOIN users u ON u.id = wf.citizen_id
        ORDER BY wf.created_at DESC
    """).fetchall()
    return render_template(
        'feedback_management.html',
        feedbacks=feedbacks,
        status_options=WEBSITE_FEEDBACK_STATUSES
    )

@app.route('/feedback/<int:feedback_id>/status', methods=['POST'])
@role_required(['officer', 'admin'])
def update_feedback_status(feedback_id):
    status = request.form.get('status', '').strip()
    if status not in WEBSITE_FEEDBACK_STATUSES:
        flash("Select a valid feedback status.", "warning")
        return redirect(url_for('feedback_management'))

    cursor = g.db.execute("""
        UPDATE website_feedback
        SET status = ?, updated_by_user_id = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (status, g.user['id'], feedback_id))
    if cursor.rowcount != 1:
        g.db.rollback()
        flash("Feedback record not found.", "danger")
        return redirect(url_for('feedback_management'))
    g.db.commit()
    flash("Feedback status updated.", "success")
    return redirect(url_for('feedback_management'))


# -------------------------------------------------------------
# Authentication Routes
# -------------------------------------------------------------
@app.route('/api/health/supabase')
def supabase_health():
    return jsonify(supabase_service.health())


@app.route('/api/locations/districts')
def location_districts():
    cursor = g.db.cursor()
    rows = cursor.execute("""
        SELECT d.id, d.name
        FROM districts d
        JOIN states s ON s.id = d.state_id
        WHERE d.active = 1 AND s.active = 1 AND s.name = 'Karnataka'
        ORDER BY d.name
    """).fetchall()
    return jsonify([dict(row) for row in rows])


@app.route('/api/locations/taluks')
def location_taluks():
    district_id = request.args.get('district_id', '').strip()
    if not district_id:
        return jsonify({'error': 'district_id is required'}), 400
    cursor = g.db.cursor()
    rows = cursor.execute("""
        SELECT t.id, t.name
        FROM taluks t
        JOIN districts d ON d.id = t.district_id
        WHERE t.active = 1 AND d.active = 1 AND t.district_id = ?
        ORDER BY t.name
    """, (district_id,)).fetchall()
    return jsonify([dict(row) for row in rows])


@app.route('/api/locations/gram-panchayats')
def location_gram_panchayats():
    taluk_id = request.args.get('taluk_id', '').strip()
    if not taluk_id:
        return jsonify({'error': 'taluk_id is required'}), 400
    cursor = g.db.cursor()
    rows = cursor.execute("""
        SELECT gp.id, gp.name, gp.lgd_code, p.id AS panchayat_id
        FROM gram_panchayats gp
        JOIN taluks t ON t.id = gp.taluk_id
        JOIN panchayats p ON p.code = gp.lgd_code
        WHERE gp.active = 1 AND t.active = 1 AND gp.taluk_id = ?
        ORDER BY gp.name
    """, (taluk_id,)).fetchall()
    return jsonify([dict(row) for row in rows])


@app.route('/api/locations/panchayat')
def location_for_panchayat():
    panchayat_id = request.args.get('panchayat_id', type=int)
    if not panchayat_id:
        return jsonify({'error': 'panchayat_id is required'}), 400
    cursor = g.db.cursor()
    location = cursor.execute("""
        SELECT gp.id AS gram_panchayat_id, t.id AS taluk_id, d.id AS district_id
        FROM panchayats p
        JOIN gram_panchayats gp ON gp.lgd_code = p.code AND gp.active = 1
        JOIN taluks t ON t.id = gp.taluk_id AND t.active = 1
        JOIN districts d ON d.id = t.district_id AND d.active = 1
        WHERE p.id = ?
    """, (panchayat_id,)).fetchone()
    if not location:
        return jsonify({'error': 'Panchayat location not found'}), 404
    return jsonify(dict(location))


def safe_next_url(next_page):
    if (
        next_page
        and next_page.startswith('/')
        and not next_page.startswith('//')
        and '\\' not in next_page
    ):
        return next_page
    return None


def dashboard_url_for_role(role):
    role_routes = {
        'citizen': 'citizen_dashboard',
        'officer': 'officer_dashboard',
        'admin': 'admin_dashboard',
        'district_officer': 'district_dashboard',
    }
    return url_for(role_routes.get(role, 'index'))


def login_otp_rate_key(value, purpose):
    secret_key = app.config['SECRET_KEY']
    if isinstance(secret_key, str):
        secret_key = secret_key.encode('utf-8')
    return hmac.new(
        secret_key,
        f'login-otp:{purpose}:{value}'.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()


def login_otp_hash(email, otp, challenge_hash):
    return login_otp_rate_key(
        f'{email.strip().lower()}:{challenge_hash}:{otp}', 'code'
    )


def login_otp_challenge_hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def login_otp_send(user, otp):
    subject, plain_text, html_body = email_service.login_otp_email_content(otp)
    email_service.send_notification_email(
        configured_mail_settings(), user['email'], subject, plain_text, html_body
    )


def login_otp_wait_seconds(challenge):
    if not challenge or not challenge['last_sent_at']:
        return 0
    row = g.db.execute("""
        SELECT MAX(0, CAST(60 - ((julianday('now') - julianday(?)) * 86400) AS INTEGER))
    """, (challenge['last_sent_at'],)).fetchone()
    return int(row[0] or 0)


def _handle_role_login(expected_role=None, template_name='auth/login_citizen.html', allowed_roles=None):
    if g.user:
        return redirect(dashboard_url_for_role(g.user['role']))

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        user = g.db.execute(
            'SELECT * FROM users WHERE LOWER(email) = ?', (email,)
        ).fetchone()

        valid_credentials = bool(
            user
            and user['account_status'] == 'active'
            and (user['role'] != 'citizen' or user['email_verified'] == 1)
            and check_password_hash(user['password_hash'], password)
        )
        if valid_credentials and (
            (expected_role and user['role'] != expected_role)
            or (allowed_roles is not None and user['role'] not in allowed_roles)
        ):
            role_labels = {
                'citizen': 'Citizen', 'officer': 'Gram Panchayat Officer',
                'admin': 'Admin', 'district_officer': 'District Officer',
            }
            expected_label = (
                role_labels.get(expected_role, expected_role)
                if expected_role
                else 'authorized staff'
            )
            flash(
                f"Access denied: This portal is for {expected_label} accounts only.",
                'danger',
            )
            return render_template(template_name), 403

        if valid_credentials:
            ip_hash = login_otp_rate_key(request.remote_addr or 'unknown', 'ip')
            recent_ip = g.db.execute("""
                SELECT COALESCE(SUM(1 + resend_count), 0)
                FROM login_otp_challenges
                WHERE ip_hash = ? AND created_at > datetime('now', '-1 hour')
            """, (ip_hash,)).fetchone()[0]
            recent_account = g.db.execute("""
                SELECT COALESCE(SUM(1 + resend_count), 0)
                FROM login_otp_challenges
                WHERE user_id = ? AND created_at > datetime('now', '-1 hour')
            """, (user['id'],)).fetchone()[0]
            if recent_ip >= 5 or recent_account >= 3:
                flash('Please wait before requesting another login verification code.', 'warning')
                return render_template(template_name), 429

            challenge_token = secrets.token_urlsafe(32)
            challenge_hash = login_otp_challenge_hash(challenge_token)
            otp = f'{secrets.randbelow(900000) + 100000:06d}'
            g.db.execute('BEGIN IMMEDIATE')
            g.db.execute("""
                UPDATE login_otp_challenges
                SET invalidated_at = CURRENT_TIMESTAMP
                WHERE user_id = ? AND invalidated_at IS NULL AND consumed_at IS NULL
            """, (user['id'],))
            g.db.execute("""
                INSERT INTO login_otp_challenges
                    (challenge_hash, user_id, ip_hash, otp_hash, expires_at, last_sent_at)
                VALUES (?, ?, ?, ?, strftime('%Y-%m-%d %H:%M:%f', 'now', '+5 minutes'), CURRENT_TIMESTAMP)
            """, (
                challenge_hash, user['id'], ip_hash,
                login_otp_hash(user['email'], otp, challenge_hash),
            ))
            g.db.commit()
            session.clear()
            session['pending_login_otp'] = challenge_token
            session['pending_login_next'] = safe_next_url(request.args.get('next'))
            session['pending_login_portal'] = 'citizen' if expected_role == 'citizen' else 'staff'

            if not Config.MAIL_ENABLED:
                g.db.execute(
                    'UPDATE login_otp_challenges SET invalidated_at = CURRENT_TIMESTAMP WHERE challenge_hash = ?',
                    (challenge_hash,),
                )
                g.db.commit()
                session.clear()
                flash('Login verification email is temporarily unavailable. Please try again later.', 'danger')
                return render_template(template_name), 503
            try:
                login_otp_send(user, otp)
            except (
                ValueError, RuntimeError, OSError, smtplib.SMTPException,
                email_service.SMTPDNSResolutionError,
                email_service.SMTPConnectivityError,
            ) as error:
                app.logger.warning(
                    'Login OTP email submission failed: %s',
                    email_service.smtp_error_message(error),
                )
                g.db.execute(
                    'UPDATE login_otp_challenges SET invalidated_at = CURRENT_TIMESTAMP WHERE challenge_hash = ?',
                    (challenge_hash,),
                )
                g.db.commit()
                session.clear()
                flash('We could not send the login verification email. Please try again later.', 'danger')
                return render_template(template_name), 503

            flash('A login verification code has been sent to your registered email.', 'info')
            return redirect(url_for('verify_login_otp'))

        flash("Invalid email or password. Please try again.", "danger")

    return render_template(template_name)


@app.route('/login', methods=['GET', 'POST'])
def login():
    # The public sign-in entry point is intentionally citizen-only. Staff portals
    # remain available at their dedicated URLs below.
    return _handle_role_login(expected_role='citizen', template_name='auth/login_citizen.html')


@app.route('/login/citizen', methods=['GET', 'POST'])
@app.route('/citizen/login', methods=['GET', 'POST'])
def login_citizen():
    return _handle_role_login(expected_role='citizen', template_name='auth/login_citizen.html')


@app.route('/staff/login', methods=['GET', 'POST'])
def login_staff():
    return _handle_role_login(
        expected_role=None,
        template_name='auth/login_staff.html',
        allowed_roles={'admin', 'officer', 'district_officer'},
    )


@app.route('/login/officer', methods=['GET', 'POST'])
@app.route('/officer/login', methods=['GET', 'POST'])
def login_officer():
    return _handle_role_login(
        expected_role='officer', template_name='auth/login_staff.html'
    )


@app.route('/login/admin', methods=['GET', 'POST'])
@app.route('/admin/login', methods=['GET', 'POST'])
def login_admin():
    return _handle_role_login(
        expected_role='admin', template_name='auth/login_staff.html'
    )


@app.route('/login/verify-otp', methods=['GET', 'POST'])
def verify_login_otp():
    def login_portal_endpoint():
        return 'login_staff' if session.get('pending_login_portal') == 'staff' else 'login_citizen'

    challenge_token = session.get('pending_login_otp')
    challenge_hash = login_otp_challenge_hash(challenge_token) if challenge_token else None
    challenge = g.db.execute(
        'SELECT * FROM login_otp_challenges WHERE challenge_hash = ?',
        (challenge_hash,),
    ).fetchone() if challenge_hash else None
    wait_seconds = login_otp_wait_seconds(challenge)

    if request.method == 'POST' and request.form.get('action') == 'resend':
        if not challenge or challenge['invalidated_at'] or challenge['consumed_at']:
            session.clear()
            flash('This login verification request is no longer valid. Please sign in again.', 'danger')
            return redirect(url_for(login_portal_endpoint()))
        if wait_seconds > 0:
            flash('Please wait 60 seconds before requesting another code.', 'warning')
            return render_template('auth/login_otp.html', resend_wait_seconds=wait_seconds)

        recent_ip = g.db.execute("""
            SELECT COALESCE(SUM(1 + resend_count), 0)
            FROM login_otp_challenges
            WHERE ip_hash = ? AND created_at > datetime('now', '-1 hour')
        """, (challenge['ip_hash'],)).fetchone()[0]
        recent_account = g.db.execute("""
            SELECT COALESCE(SUM(1 + resend_count), 0)
            FROM login_otp_challenges
            WHERE user_id = ? AND created_at > datetime('now', '-1 hour')
        """, (challenge['user_id'],)).fetchone()[0]
        if recent_ip >= 5 or recent_account >= 3:
            flash('Please wait before requesting another login verification code.', 'warning')
            return render_template('auth/login_otp.html', resend_wait_seconds=0), 429

        user = g.db.execute(
            "SELECT id, email FROM users WHERE id = ? AND account_status = 'active'",
            (challenge['user_id'],),
        ).fetchone()
        if not user:
            session.clear()
            flash('This login verification request is no longer valid. Please sign in again.', 'danger')
            return redirect(url_for(login_portal_endpoint()))
        otp = f'{secrets.randbelow(900000) + 100000:06d}'
        new_hash = login_otp_hash(user['email'], otp, challenge_hash)
        g.db.execute("""
            UPDATE login_otp_challenges
            SET otp_hash = ?, expires_at = strftime('%Y-%m-%d %H:%M:%f', 'now', '+5 minutes'),
                attempts = 0, resend_count = resend_count + 1,
                last_sent_at = CURRENT_TIMESTAMP
            WHERE challenge_hash = ? AND invalidated_at IS NULL AND consumed_at IS NULL
        """, (new_hash, challenge_hash))
        g.db.commit()
        try:
            login_otp_send(user, otp)
        except (
            ValueError, RuntimeError, OSError, smtplib.SMTPException,
            email_service.SMTPDNSResolutionError,
            email_service.SMTPConnectivityError,
        ) as error:
            app.logger.warning(
                'Login OTP resend failed: %s', email_service.smtp_error_message(error)
            )
            g.db.execute(
                'UPDATE login_otp_challenges SET invalidated_at = CURRENT_TIMESTAMP WHERE challenge_hash = ?',
                (challenge_hash,),
            )
            g.db.commit()
            session.clear()
            flash('We could not send the login verification email. Please sign in again later.', 'danger')
            return redirect(url_for(login_portal_endpoint())), 503
        flash('A new login verification code has been sent.', 'success')
        return render_template('auth/login_otp.html', resend_wait_seconds=60)

    if request.method == 'POST':
        otp = request.form.get('otp', '').strip()
        if not challenge or challenge['invalidated_at'] or challenge['consumed_at']:
            flash('That login verification code is invalid or expired. Please sign in again.', 'danger')
            return render_template('auth/login_otp.html', resend_wait_seconds=0)
        if g.db.execute("""
            SELECT 1 FROM login_otp_challenges
            WHERE challenge_hash = ? AND expires_at <= strftime('%Y-%m-%d %H:%M:%f', 'now')
        """, (challenge_hash,)).fetchone():
            g.db.execute(
                'UPDATE login_otp_challenges SET invalidated_at = CURRENT_TIMESTAMP WHERE challenge_hash = ?',
                (challenge_hash,),
            )
            g.db.commit()
            flash('That login verification code has expired. Please sign in again.', 'danger')
            return render_template('auth/login_otp.html', resend_wait_seconds=0)
        if challenge['attempts'] >= 5:
            flash('Too many incorrect attempts. Please sign in again to request a new code.', 'danger')
            return render_template('auth/login_otp.html', resend_wait_seconds=0)

        user = g.db.execute(
            "SELECT * FROM users WHERE id = ? AND account_status = 'active'",
            (challenge['user_id'],),
        ).fetchone()
        valid_account = bool(user)
        if valid_account and user['role'] == 'citizen':
            valid_account = user['email_verified'] == 1
        valid = bool(valid_account and re.fullmatch(r'\d{6}', otp or ''))
        if valid:
            valid = hmac.compare_digest(
                challenge['otp_hash'], login_otp_hash(user['email'], otp, challenge_hash)
            )
        if not valid:
            attempts = challenge['attempts'] + 1
            g.db.execute("""
                UPDATE login_otp_challenges
                SET attempts = ?, invalidated_at = CASE WHEN ? >= 5 THEN CURRENT_TIMESTAMP ELSE invalidated_at END
                WHERE challenge_hash = ? AND consumed_at IS NULL
            """, (attempts, attempts, challenge_hash))
            g.db.commit()
            flash(
                'Too many incorrect attempts. Please sign in again to request a new code.'
                if attempts >= 5 else 'That login verification code is incorrect. Please try again.',
                'danger',
            )
            return render_template('auth/login_otp.html', resend_wait_seconds=0)

        next_target = safe_next_url(session.get('pending_login_next'))
        consumed = g.db.execute("""
            UPDATE login_otp_challenges
            SET verified_at = CURRENT_TIMESTAMP, consumed_at = CURRENT_TIMESTAMP,
                otp_hash = ''
            WHERE challenge_hash = ? AND invalidated_at IS NULL AND consumed_at IS NULL
        """, (challenge_hash,)).rowcount
        if consumed != 1:
            g.db.rollback()
            session.clear()
            flash('That login verification code is no longer valid. Please sign in again.', 'danger')
            return redirect(url_for(login_portal_endpoint()))
        g.db.commit()
        # Clear and rebuild the session only after the one-time code has been
        # consumed. This prevents a pending login from becoming authenticated.
        session.clear()
        session['csrf_token'] = generate_csrf_token()
        session['user_id'] = user['id']
        session['role'] = user['role']
        flash(f"Welcome back, {user['name']}!", 'success')
        return redirect(next_target or dashboard_url_for_role(user['role']))

    if not challenge or challenge['invalidated_at'] or challenge['consumed_at']:
        flash('Your login verification request has expired. Please sign in again.', 'danger')
        return redirect(url_for(login_portal_endpoint()))
    return render_template('auth/login_otp.html', resend_wait_seconds=wait_seconds)


def password_reset_rate_key(value, purpose):
    secret_key = app.config['SECRET_KEY']
    if isinstance(secret_key, str):
        secret_key = secret_key.encode('utf-8')
    return hmac.new(
        secret_key,
        f'password-reset:{purpose}:{value}'.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()


def password_reset_otp_hash(email, otp, challenge_hash):
    return password_reset_rate_key(f'{email.strip().lower()}:{challenge_hash}:{otp}', 'otp')


def password_reset_otp_challenge_hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def password_reset_otp_session_challenge():
    return session.get('password_reset_otp_challenge')


def password_reset_otp_clear_session():
    session.pop('password_reset_otp_challenge', None)
    session.pop('password_reset_otp_verified', None)


def password_reset_otp_send(user, challenge_hash, otp):
    subject, plain_text, html_body = email_service.password_reset_otp_email_content(otp)
    email_service.send_notification_email(
        configured_mail_settings(), user['email'], subject, plain_text, html_body
    )


@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        if not valid_account_email(email):
            email = email[:254]
        ip_hash = password_reset_rate_key(request.remote_addr or 'unknown', 'ip')
        email_hash = password_reset_rate_key(email, 'email')

        g.db.execute('BEGIN IMMEDIATE')
        g.db.execute(
            "DELETE FROM password_reset_requests WHERE created_at <= datetime('now', '-1 hour')"
        )
        ip_requests = g.db.execute("""
            SELECT COUNT(*) FROM password_reset_requests
            WHERE ip_hash = ? AND created_at > datetime('now', '-1 hour')
        """, (ip_hash,)).fetchone()[0]
        email_requests = g.db.execute("""
            SELECT COUNT(*) FROM password_reset_requests
            WHERE email_hash = ? AND created_at > datetime('now', '-1 hour')
        """, (email_hash,)).fetchone()[0]
        if ip_requests >= 5 or email_requests >= 3:
            g.db.commit()
            flash('Please wait before requesting another password reset.', 'warning')
            return render_template('auth/forgot_password.html'), 429
        g.db.execute(
            'INSERT INTO password_reset_requests (ip_hash, email_hash) VALUES (?, ?)',
            (ip_hash, email_hash),
        )
        user = g.db.execute("""
            SELECT id, email FROM users
            WHERE LOWER(email) = ? AND account_status = 'active'
        """, (email,)).fetchone()
        challenge_token = secrets.token_urlsafe(32)
        challenge_hash = password_reset_otp_challenge_hash(challenge_token)
        otp = f'{secrets.randbelow(900000) + 100000:06d}' if user else None
        otp_hash = password_reset_otp_hash(email, otp, challenge_hash) if otp else None
        if user:
            g.db.execute("""
                UPDATE password_reset_otp_challenges
                SET invalidated_at = CURRENT_TIMESTAMP
                WHERE user_id = ? AND invalidated_at IS NULL
            """, (user['id'],))
        g.db.execute("""
            INSERT INTO password_reset_otp_challenges
                (challenge_hash, user_id, email_hash, otp_hash, expires_at, last_sent_at)
            VALUES (?, ?, ?, ?, strftime('%Y-%m-%d %H:%M:%f', 'now', '+5 minutes'),
                    CASE WHEN ? IS NOT NULL THEN CURRENT_TIMESTAMP ELSE NULL END)
        """, (challenge_hash, user['id'] if user else None, email_hash, otp_hash, otp_hash))
        g.db.commit()
        session['password_reset_otp_challenge'] = challenge_token
        session.pop('password_reset_otp_verified', None)

        if user and Config.MAIL_ENABLED:
            try:
                password_reset_otp_send(user, challenge_hash, otp)
            except (
                ValueError, RuntimeError, OSError, smtplib.SMTPException,
                email_service.SMTPDNSResolutionError,
                email_service.SMTPConnectivityError,
            ) as error:
                app.logger.warning(
                    'Password reset OTP email submission failed: %s',
                    email_service.smtp_error_message(error),
                )
                g.db.execute(
                    'UPDATE password_reset_otp_challenges SET invalidated_at = CURRENT_TIMESTAMP WHERE challenge_hash = ?',
                    (challenge_hash,),
                )
                g.db.commit()

        flash(
            'If an active account matches that email address, a verification code will be sent.',
            'info',
        )
        return redirect(url_for('verify_password_reset_otp'))

    return render_template('auth/forgot_password.html')


@app.route('/forgot-password/verify', methods=['GET', 'POST'])
def verify_password_reset_otp():
    challenge_token = password_reset_otp_session_challenge()
    challenge_hash = password_reset_otp_challenge_hash(challenge_token) if challenge_token else None
    challenge = g.db.execute(
        'SELECT * FROM password_reset_otp_challenges WHERE challenge_hash = ?',
        (challenge_hash,),
    ).fetchone() if challenge_hash else None
    resend_wait_seconds = 0
    if challenge and challenge['last_sent_at']:
        wait_row = g.db.execute("""
            SELECT MAX(0, CAST(60 - ((julianday('now') - julianday(?)) * 86400) AS INTEGER))
        """, (challenge['last_sent_at'],)).fetchone()
        resend_wait_seconds = int(wait_row[0] or 0)

    if request.method == 'POST' and request.form.get('action') == 'resend':
        if not challenge or challenge['invalidated_at'] or challenge['verified_at']:
            flash('This password reset request is no longer valid. Please start again.', 'danger')
            return redirect(url_for('forgot_password'))
        if g.db.execute("""SELECT 1 FROM password_reset_otp_challenges
                          WHERE challenge_hash = ? AND last_sent_at > datetime('now', '-60 seconds')""",
                        (challenge_hash,)).fetchone():
            flash('Please wait 60 seconds before requesting another code.', 'warning')
            return render_template('auth/verify_otp.html', resend_wait_seconds=resend_wait_seconds or 60)
        if not challenge['user_id']:
            flash('If an active account matches that email address, a new verification code will be sent.', 'info')
            return render_template('auth/verify_otp.html', resend_wait_seconds=resend_wait_seconds)
        user = g.db.execute('SELECT id, email FROM users WHERE id = ? AND account_status = \'active\'',
                            (challenge['user_id'],)).fetchone()
        otp = f'{secrets.randbelow(900000) + 100000:06d}'
        try:
            password_reset_otp_send(user, challenge_hash, otp)
        except (ValueError, RuntimeError, OSError, smtplib.SMTPException,
                email_service.SMTPDNSResolutionError, email_service.SMTPConnectivityError) as error:
            app.logger.warning('Password reset OTP resend failed: %s', email_service.smtp_error_message(error))
            flash('We could not send a new code. Please try again later.', 'danger')
            return render_template('auth/verify_otp.html', resend_wait_seconds=resend_wait_seconds), 503
        g.db.execute("""
            UPDATE password_reset_otp_challenges
            SET otp_hash = ?, expires_at = strftime('%Y-%m-%d %H:%M:%f', 'now', '+5 minutes'),
                attempts = 0, resend_count = resend_count + 1,
                last_sent_at = CURRENT_TIMESTAMP, verified_at = NULL
            WHERE challenge_hash = ? AND invalidated_at IS NULL
        """, (password_reset_otp_hash(user['email'], otp, challenge_hash), challenge_hash))
        g.db.commit()
        flash('A new verification code has been sent.', 'success')
        return render_template('auth/verify_otp.html', resend_wait_seconds=60)

    if request.method == 'POST':
        otp = request.form.get('otp', '').strip()
        if not challenge or challenge['invalidated_at'] or challenge['verified_at']:
            flash('That verification code is invalid or expired. Please start again.', 'danger')
            return render_template('auth/verify_otp.html', resend_wait_seconds=resend_wait_seconds)
        if g.db.execute("SELECT 1 FROM password_reset_otp_challenges WHERE challenge_hash = ? AND expires_at <= strftime('%Y-%m-%d %H:%M:%f', 'now')", (challenge_hash,)).fetchone():
            g.db.execute('UPDATE password_reset_otp_challenges SET invalidated_at = CURRENT_TIMESTAMP WHERE challenge_hash = ?', (challenge_hash,))
            g.db.commit()
            flash('That verification code has expired. Please request a new code.', 'danger')
            return render_template('auth/verify_otp.html', resend_wait_seconds=resend_wait_seconds)
        if challenge['attempts'] >= 5:
            flash('Too many incorrect attempts. Please request a new code.', 'danger')
            return render_template('auth/verify_otp.html', resend_wait_seconds=resend_wait_seconds)
        # The email is not stored in plaintext in the challenge. Recompute using the
        # registered account email, and keep the submitted address out of the session.
        if challenge['user_id']:
            account = g.db.execute('SELECT email FROM users WHERE id = ?', (challenge['user_id'],)).fetchone()
            valid = bool(account and challenge['otp_hash']) and re.fullmatch(r'\d{6}', otp or '') is not None and hmac.compare_digest(
                challenge['otp_hash'], password_reset_otp_hash(account['email'], otp, challenge_hash)
            )
        else:
            valid = False
        if not valid:
            new_attempts = challenge['attempts'] + 1
            g.db.execute('UPDATE password_reset_otp_challenges SET attempts = ? WHERE challenge_hash = ?', (new_attempts, challenge_hash))
            g.db.commit()
            remaining = max(0, 5 - new_attempts)
            flash('That verification code is incorrect. Please try again.' if remaining else 'Too many incorrect attempts. Please request a new code.', 'danger')
            return render_template('auth/verify_otp.html', resend_wait_seconds=resend_wait_seconds)
        g.db.execute('UPDATE password_reset_otp_challenges SET verified_at = CURRENT_TIMESTAMP, otp_hash = NULL WHERE challenge_hash = ?', (challenge_hash,))
        g.db.commit()
        session['password_reset_otp_verified'] = challenge_token
        return redirect(url_for('reset_password_otp'))

    return render_template('auth/verify_otp.html', resend_wait_seconds=resend_wait_seconds)


@app.route('/reset-password/otp', methods=['GET', 'POST'])
def reset_password_otp():
    challenge_token = password_reset_otp_session_challenge()
    challenge_hash = password_reset_otp_challenge_hash(challenge_token) if challenge_token else None
    if not challenge_token or session.get('password_reset_otp_verified') != challenge_token:
        flash('Verify the email code before choosing a new password.', 'danger')
        return redirect(url_for('forgot_password'))
    challenge = g.db.execute('SELECT * FROM password_reset_otp_challenges WHERE challenge_hash = ?', (challenge_hash,)).fetchone()
    if not challenge or not challenge['verified_at'] or challenge['invalidated_at']:
        password_reset_otp_clear_session()
        flash('This password reset request is no longer valid. Please start again.', 'danger')
        return redirect(url_for('forgot_password'))
    if request.method == 'POST':
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        if (len(password) < 8 or len(password) > 128 or not re.search(r'[A-Z]', password)
                or not re.search(r'[a-z]', password) or not re.search(r'\d', password)):
            flash('Password must be 8-128 characters and include uppercase, lowercase, and a number.', 'warning')
            return render_template('auth/reset_password.html', otp_reset=True)
        if password != confirm_password:
            flash('New password and confirmation do not match.', 'warning')
            return render_template('auth/reset_password.html', otp_reset=True)
        g.db.execute('BEGIN IMMEDIATE')
        record = g.db.execute("""SELECT * FROM password_reset_otp_challenges
                               WHERE challenge_hash = ? AND verified_at IS NOT NULL
                                 AND invalidated_at IS NULL""", (challenge_hash,)).fetchone()
        updated = g.db.execute("UPDATE users SET password_hash = ? WHERE id = ? AND account_status = 'active'",
                               (generate_password_hash(password), record['user_id'] if record else None)).rowcount if record else 0
        consumed = g.db.execute("UPDATE password_reset_otp_challenges SET invalidated_at = CURRENT_TIMESTAMP WHERE challenge_hash = ? AND verified_at IS NOT NULL AND invalidated_at IS NULL",
                                (challenge_hash,)).rowcount
        if updated != 1 or consumed != 1:
            g.db.rollback()
            password_reset_otp_clear_session()
            flash('This password reset request is no longer valid. Please start again.', 'danger')
            return redirect(url_for('forgot_password'))
        g.db.commit()
        password_reset_otp_clear_session()
        flash('Your password has been reset. You can now sign in with your new password.', 'success')
        return redirect(url_for('login_citizen'))
    return render_template('auth/reset_password.html', otp_reset=True)


@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()

    def inspect_reset_token():
        row = g.db.execute("""
            SELECT user_id, used_at,
                   (expires_at > strftime('%Y-%m-%d %H:%M:%f', 'now')) AS is_unexpired
            FROM password_reset_tokens
            WHERE token_hash = ?
        """, (token_hash,)).fetchone()
        if not row or row['used_at'] is not None:
            return None, 'invalid'
        if not row['is_unexpired']:
            return None, 'expired'
        return row, 'valid'

    active_row, token_status = inspect_reset_token()
    if not active_row:
        if token_status == 'expired':
            flash('This password reset link is invalid or has expired (links expire after 30 minutes). Request a new link.', 'danger')
        else:
            flash('This password reset link is invalid or has expired. Request a new link.', 'danger')
        return render_template('auth/reset_password.html', token=None, token_status=token_status)

    if request.method == 'POST':
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        if (
            len(password) < 8
            or len(password) > 128
            or not re.search(r'[A-Z]', password)
            or not re.search(r'[a-z]', password)
            or not re.search(r'\d', password)
        ):
            flash(
                'Password must be 8-128 characters and include uppercase, lowercase, and a number.',
                'warning',
            )
            return render_template('auth/reset_password.html', token=token, token_status='valid')
        if password != confirm_password:
            flash('New password and confirmation do not match.', 'warning')
            return render_template('auth/reset_password.html', token=token, token_status='valid')

        g.db.execute('BEGIN IMMEDIATE')
        reset_record, post_status = inspect_reset_token()
        if not reset_record:
            g.db.rollback()
            flash('This password reset link is invalid or has expired. Request a new link.', 'danger')
            return render_template('auth/reset_password.html', token=None, token_status=post_status)
        password_updated = g.db.execute("""
            UPDATE users SET password_hash = ?
            WHERE id = ? AND account_status = 'active'
        """, (generate_password_hash(password), reset_record['user_id'])).rowcount
        token_used = g.db.execute("""
            UPDATE password_reset_tokens SET used_at = CURRENT_TIMESTAMP
            WHERE token_hash = ? AND used_at IS NULL
              AND expires_at > strftime('%Y-%m-%d %H:%M:%f', 'now')
        """, (token_hash,)).rowcount
        if password_updated != 1 or token_used != 1:
            g.db.rollback()
            flash('This password reset link is invalid or has expired. Request a new link.', 'danger')
            return render_template('auth/reset_password.html', token=None, token_status='invalid')
        g.db.commit()
        changed_user = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (reset_record['user_id'],)).fetchone()
        queue_email_notification(
            f'account:password-changed:{reset_record["user_id"]}:{token_hash[:16]}',
            'PASSWORD_CHANGED', changed_user, title='Password changed successfully',
            description='Your SmartGram password was changed. If you did not make this change, contact support immediately.',
            link=url_for('login', _external=True),
        )
        flash('Your password has been reset. You can now sign in with your new password.', 'success')
        return redirect(url_for('login'))

    return render_template('auth/reset_password.html', token=token, token_status='valid')


def registration_secret_hash(value):
    secret_key = app.config['SECRET_KEY']
    if isinstance(secret_key, str):
        secret_key = secret_key.encode('utf-8')
    return hmac.new(secret_key, value.encode('utf-8'), hashlib.sha256).hexdigest()


def registration_cipher():
    secret_key = app.config['SECRET_KEY']
    if isinstance(secret_key, str):
        secret_key = secret_key.encode('utf-8')
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret_key).digest()))


def registration_otp_hash(email, otp):
    return registration_secret_hash(f'registration-otp:{email}:{otp}')


def clear_pending_registration():
    token = session.pop('registration_pending_token', None)
    if token:
        g.db.execute(
            'DELETE FROM pending_citizen_registrations WHERE token_hash = ?',
            (registration_secret_hash(token),),
        )
        g.db.commit()


def cleanup_expired_pending_registrations():
    g.db.execute(
        "DELETE FROM pending_citizen_registrations WHERE otp_expires_at <= CURRENT_TIMESTAMP"
    )
    g.db.commit()


def get_pending_registration():
    token = session.get('registration_pending_token')
    if not token:
        return None
    pending = g.db.execute("""
        SELECT * FROM pending_citizen_registrations
        WHERE token_hash = ? AND otp_expires_at > CURRENT_TIMESTAMP
    """, (registration_secret_hash(token),)).fetchone()
    if not pending:
        session.pop('registration_pending_token', None)
    return pending


def send_registration_otp(email, otp):
    subject, plain_text, html_body = email_service.registration_otp_email_content(otp)
    email_service.send_notification_email(
        configured_mail_settings(), email, subject, plain_text, html_body
    )


def registration_form_redirect(message, category='warning'):
    flash(message, category)
    return redirect(url_for('register'))


@app.route('/register', methods=['GET', 'POST'])
def register():
    if g.user:
        return redirect(url_for('index'))

    cleanup_expired_pending_registrations()
    if request.method == 'GET':
        if request.args.get('change') == '1':
            clear_pending_registration()
        elif get_pending_registration():
            return redirect(url_for('verify_registration_email'))
        return render_template('auth/register.html')

    name = ' '.join(request.form.get('name', '').split())
    email = request.form.get('email', '').strip().lower()
    phone = request.form.get('phone', '').strip()
    password = request.form.get('password', '')
    confirm_password = request.form.get('confirm_password', '')
    state_id = request.form.get('state_id', '').strip()
    district_id = request.form.get('district_id', '').strip()
    taluk_id = request.form.get('taluk_id', '').strip()
    gram_panchayat_id = request.form.get('gram_panchayat_id', '').strip()
    village_name = request.form.get('village_name', '').strip() or None
    address = request.form.get('address', '').strip() or None

    if not all((name, email, phone, password, confirm_password, state_id, district_id, taluk_id, gram_panchayat_id)):
        return registration_form_redirect('Please fill in all required fields.')
    if not valid_person_name(name):
        return registration_form_redirect('Enter a valid full name using letters only.')
    if not valid_account_email(email):
        return registration_form_redirect('Enter a valid email address.')
    if not re.fullmatch(r'[6-9]\d{9}', phone):
        return registration_form_redirect('Enter a valid Indian 10-digit mobile number.')
    if len(password) < 8 or not re.search(r'[A-Z]', password) or not re.search(r'[a-z]', password) or not re.search(r'\d', password):
        return registration_form_redirect('Password must be at least 8 characters and include uppercase, lowercase, and a number.')
    if password != confirm_password:
        return registration_form_redirect('Password and confirm password do not match.')
    if request.form.get('terms') != 'on':
        return registration_form_redirect('You must accept the Terms & Conditions and Privacy Policy.')

    cursor = g.db.cursor()
    location = cursor.execute("""
        SELECT gp.id AS gp_id, gp.lgd_code,
               t.id AS taluk_id, d.id AS district_id, s.id AS state_id
        FROM gram_panchayats gp
        JOIN taluks t ON t.id = gp.taluk_id
        JOIN districts d ON d.id = t.district_id
        JOIN states s ON s.id = d.state_id
        WHERE gp.id = ? AND gp.active = 1
          AND t.id = ? AND t.active = 1
          AND d.id = ? AND d.active = 1
          AND s.id = ? AND s.active = 1
    """, (gram_panchayat_id, taluk_id, district_id, state_id)).fetchone()
    if not location:
        return registration_form_redirect('The selected administrative location is invalid or inactive.', 'danger')

    panchayat = cursor.execute(
        'SELECT id FROM panchayats WHERE code = ?', (location['lgd_code'],)
    ).fetchone()
    if not panchayat:
        return registration_form_redirect('The selected Gram Panchayat is not available in the SmartGram directory.', 'danger')

    # Starting over invalidates any older pending registration in this browser session.
    clear_pending_registration()
    # Keep duplicate responses intentionally generic to avoid confirming whether an email is registered.
    g.db.execute('BEGIN IMMEDIATE')
    g.db.execute("DELETE FROM pending_citizen_registrations WHERE otp_expires_at <= CURRENT_TIMESTAMP")
    duplicate = g.db.execute("""
        SELECT 1 FROM users WHERE LOWER(email) = ? OR phone = ?
        UNION ALL
        SELECT 1 FROM pending_citizen_registrations WHERE email = ?
        LIMIT 1
    """, (email, phone, email)).fetchone()
    if duplicate:
        g.db.rollback()
        return registration_form_redirect('This registration could not be started. Please check the details or sign in if you already have an account.')

    pending_token = secrets.token_urlsafe(32)
    otp = f'{secrets.randbelow(900000) + 100000:06d}'
    token_hash = registration_secret_hash(pending_token)
    otp_hash = registration_otp_hash(email, otp)
    g.db.execute("""
        INSERT INTO pending_citizen_registrations (
            token_hash, name, email, phone, password_hash, password_ciphertext, panchayat_id,
            address, village_name, residential_address, state_id, district_id,
            taluk_id, gram_panchayat_id, otp_hash, otp_expires_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now', '+5 minutes'))
    """, (
        token_hash, name, email, phone, generate_password_hash(password),
        registration_cipher().encrypt(password.encode('utf-8')).decode('ascii'),
        panchayat['id'], address, village_name, address, state_id,
        district_id, taluk_id, gram_panchayat_id, otp_hash,
    ))
    g.db.commit()

    try:
        send_registration_otp(email, otp)
    except Exception as error:
        g.db.execute(
            'DELETE FROM pending_citizen_registrations WHERE token_hash = ?',
            (token_hash,),
        )
        g.db.commit()
        app.logger.warning('Registration OTP email submission failed: %s', email_service.smtp_error_message(error))
        return registration_form_redirect('We could not send the verification email. Please try again later.', 'danger')

    session['registration_pending_token'] = pending_token
    return redirect(url_for('verify_registration_email'))


@app.route('/register/verify-email', methods=['GET', 'POST'])
def verify_registration_email():
    if g.user:
        return redirect(url_for('index'))

    cleanup_expired_pending_registrations()
    pending = get_pending_registration()
    if not pending:
        return registration_form_redirect('Your verification session has expired. Please start registration again.')

    if request.method == 'POST':
        action = request.form.get('action', 'verify')
        if action == 'resend':
            elapsed = g.db.execute("""
                SELECT CAST((julianday('now') - julianday(last_sent_at)) * 86400 AS INTEGER)
                FROM pending_citizen_registrations WHERE token_hash = ?
            """, (pending['token_hash'],)).fetchone()[0] or 0
            if elapsed < 60:
                flash(f'Please wait {60 - elapsed} seconds before requesting another code.', 'warning')
                return render_template('auth/verify_email.html', pending=pending, resend_wait_seconds=60 - elapsed)
            if pending['resend_count'] >= 5:
                flash('You have reached the maximum number of resend requests. Please start registration again.', 'warning')
                return render_template('auth/verify_email.html', pending=pending, resend_wait_seconds=0), 429

            otp = f'{secrets.randbelow(900000) + 100000:06d}'
            try:
                send_registration_otp(pending['email'], otp)
            except Exception as error:
                app.logger.warning('Resent registration OTP failed: %s', email_service.smtp_error_message(error))
                flash('We could not resend the verification email. Please try again later.', 'danger')
                return render_template('auth/verify_email.html', pending=pending, resend_wait_seconds=0), 503
            g.db.execute("""
                UPDATE pending_citizen_registrations
                SET otp_hash = ?, otp_expires_at = datetime('now', '+5 minutes'),
                    otp_attempts = 0, resend_count = resend_count + 1,
                    last_sent_at = CURRENT_TIMESTAMP
                WHERE token_hash = ?
            """, (registration_otp_hash(pending['email'], otp), pending['token_hash']))
            g.db.commit()
            flash('A new verification code has been sent.', 'success')
            pending = get_pending_registration()
            return render_template('auth/verify_email.html', pending=pending, resend_wait_seconds=60)

        otp = request.form.get('otp', '').strip()
        if not re.fullmatch(r'\d{6}', otp):
            flash('Enter the 6-digit verification code.', 'danger')
            return render_template('auth/verify_email.html', pending=pending, resend_wait_seconds=0)
        if pending['otp_attempts'] >= 5:
            clear_pending_registration()
            return registration_form_redirect('Too many incorrect attempts. Please start registration again.', 'danger')
        if not hmac.compare_digest(pending['otp_hash'], registration_otp_hash(pending['email'], otp)):
            new_attempts = pending['otp_attempts'] + 1
            g.db.execute(
                'UPDATE pending_citizen_registrations SET otp_attempts = ? WHERE token_hash = ?',
                (new_attempts, pending['token_hash']),
            )
            g.db.commit()
            if new_attempts >= 5:
                clear_pending_registration()
                return registration_form_redirect('Too many incorrect attempts. Please start registration again.', 'danger')
            flash('That verification code is incorrect. Please try again.', 'danger')
            return render_template('auth/verify_email.html', pending=get_pending_registration(), resend_wait_seconds=0)

        try:
            password = registration_cipher().decrypt(
                pending['password_ciphertext'].encode('ascii')
            ).decode('utf-8')
        except (InvalidToken, UnicodeDecodeError):
            clear_pending_registration()
            return registration_form_redirect('Your verification session is no longer valid. Please start registration again.', 'danger')

        supabase_result = supabase_service.sign_up_citizen(
            pending['email'],
            password,
            {
                'full_name': pending['name'],
                'mobile_number': pending['phone'],
                'role': 'citizen',
            },
        )
        if supabase_result.get('configured') and not supabase_result.get('created'):
            app.logger.warning('Supabase rejected verified citizen registration: %s', supabase_result.get('error', 'unknown error'))
            flash('Your email was verified, but the account service could not complete registration. Please try again.', 'danger')
            return render_template('auth/verify_email.html', pending=pending, resend_wait_seconds=0), 503

        g.db.execute('BEGIN IMMEDIATE')
        duplicate = g.db.execute(
            'SELECT 1 FROM users WHERE LOWER(email) = ?', (pending['email'],)
        ).fetchone()
        if duplicate:
            g.db.rollback()
            clear_pending_registration()
            return registration_form_redirect('This registration could not be completed. Please sign in if you already have an account.')
        cursor = g.db.execute("""
            INSERT INTO users (
                name, email, password_hash, role, phone, panchayat_id, address,
                village_name, residential_address, account_status,
                state_id, district_id, taluk_id, gram_panchayat_id, email_verified
            ) VALUES (?, ?, ?, 'citizen', ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, 1)
        """, (
            pending['name'], pending['email'], pending['password_hash'], pending['phone'],
            pending['panchayat_id'], pending['address'], pending['village_name'],
            pending['residential_address'], pending['state_id'], pending['district_id'],
            pending['taluk_id'], pending['gram_panchayat_id'],
        ))
        g.db.execute(
            'DELETE FROM pending_citizen_registrations WHERE token_hash = ?',
            (pending['token_hash'],),
        )
        g.db.commit()
        new_user_id = cursor.lastrowid
        session.pop('registration_pending_token', None)
        notification_service.send_notification(
            user_id=new_user_id,
            title='Welcome to SmartGram!',
            message='Your citizen account has been created. You can now report village issues, track development, and access schemes.',
            link='/citizen/dashboard',
            notification_type='success',
        )
        registered_user = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (new_user_id,)).fetchone()
        queue_email_notification(
            f'account:email-verified:{new_user_id}', 'EMAIL_VERIFIED', registered_user,
            title='Email verified successfully',
            description='Your email address has been verified and your SmartGram citizen account is active.',
            link=url_for('login_citizen', _external=True),
        )
        queue_email_notification(
            f'account:created:{new_user_id}', 'CITIZEN_REGISTERED', registered_user,
            title='Welcome to SmartGram',
            description='Your citizen account has been created successfully.',
            link=url_for('login_citizen', _external=True),
        )
        flash('Email Verified Successfully! Your SmartGram account has been created successfully. Please login to continue.', 'success')
        return redirect(url_for('login_citizen'))

    return render_template('auth/verify_email.html', pending=pending, resend_wait_seconds=0)

@app.route('/logout')
def logout():
    login_endpoints = {
        'citizen': 'login_citizen',
        'officer': 'login_officer',
        'admin': 'login_admin',
    }
    endpoint = login_endpoints.get(g.user['role']) if g.user else 'login_citizen'
    session.clear()
    flash("You have been signed out successfully.", "info")
    return redirect(url_for(endpoint))

# -------------------------------------------------------------
# Citizen Routes
# -------------------------------------------------------------
@app.route('/citizen/dashboard')
@role_required('citizen')
def citizen_dashboard():
    cursor = g.db.cursor()
    # Citizen complaints
    cursor.execute("""
        SELECT c.*, p.name as panchayat_name
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        WHERE c.citizen_id = ?
        ORDER BY c.created_at DESC
        LIMIT 6
    """, (g.user['id'],))
    my_complaints = cursor.fetchall()

    published_budget_records = []
    budget_documents = {}
    published_schemes = []
    if g.user['panchayat_id']:
        published_budget_records = cursor.execute("""
            SELECT br.*, u.name AS officer_name
            FROM budget_records br
            JOIN users u ON u.id = br.created_by_officer_id
            WHERE br.panchayat_id = ? AND br.is_published = 1
            ORDER BY br.financial_year DESC, br.updated_at DESC
        """, (g.user['panchayat_id'],)).fetchall()
        for record in published_budget_records:
            budget_documents[record['id']] = cursor.execute("""
                SELECT * FROM budget_documents
                WHERE budget_record_id = ?
                ORDER BY created_at DESC
            """, (record['id'],)).fetchall()

        published_schemes = cursor.execute("""
            SELECT *
            FROM government_schemes
            WHERE panchayat_id = ? AND is_published = 1
            ORDER BY scheme_name ASC
        """, (g.user['panchayat_id'],)).fetchall()

    feature_cards = (
        ('Report Village Problem', url_for('submit_complaint')),
        ('Track My Complaints', url_for('citizen_dashboard') + '#my-complaints'),
        ('Village Development Map', url_for('public_map')),
        ('Government Schemes', url_for('public_schemes')),
        ('Public Budget Transparency', url_for('public_budget')),
        ('Website Feedback', url_for('website_feedback')),
    )

    # Stats
    total = len(my_complaints)
    resolved = sum(1 for c in my_complaints if c['status'] == 'Resolved')
    in_progress = sum(1 for c in my_complaints if c['status'] == 'In Progress')
    pending = sum(1 for c in my_complaints if c['status'] in ('Pending', 'Assigned'))

    return render_template(
        'citizen/dashboard.html',
        my_complaints=my_complaints,
        published_budget_records=published_budget_records,
        budget_documents=budget_documents,
        published_schemes=published_schemes,
        feature_cards=feature_cards,
        total=total,
        resolved=resolved,
        in_progress=in_progress,
        pending=pending
    )

def next_complaint_identifiers(cursor, panchayat_id):
    panchayat = cursor.execute(
        "SELECT district FROM panchayats WHERE id = ?",
        (panchayat_id,)
    ).fetchone()
    if not panchayat or not panchayat['district']:
        raise ValueError("A valid Panchayat district is required to generate complaint IDs.")

    tracking_prefix = f"SG-KA-{datetime.now().year}-"
    tracking_sequence = cursor.execute("""
        SELECT COALESCE(MAX(sequence), 0) + 1
        FROM (
            SELECT CAST(SUBSTR(tracking_id, ?) AS INTEGER) AS sequence
            FROM complaints
            WHERE tracking_id LIKE ?
            UNION ALL
            SELECT CAST(SUBSTR(tracking_id, ?) AS INTEGER) AS sequence
            FROM complaint_deletion_audit
            WHERE tracking_id LIKE ?
        )
    """, (
        len(tracking_prefix) + 1, tracking_prefix + '%',
        len(tracking_prefix) + 1, tracking_prefix + '%'
    )).fetchone()[0]

    district_code = re.sub(r'[^A-Za-z0-9]', '', panchayat['district']).upper()[:3] or 'UNK'
    registration_prefix = f"KA-{district_code}-"
    registration_sequence = cursor.execute("""
        SELECT COALESCE(MAX(sequence), 0) + 1
        FROM (
            SELECT CAST(SUBSTR(registration_number, ?) AS INTEGER) AS sequence
            FROM complaints
            WHERE registration_number LIKE ?
            UNION ALL
            SELECT CAST(SUBSTR(registration_number, ?) AS INTEGER) AS sequence
            FROM complaint_deletion_audit
            WHERE registration_number LIKE ?
        )
    """, (
        len(registration_prefix) + 1, registration_prefix + '%',
        len(registration_prefix) + 1, registration_prefix + '%'
    )).fetchone()[0]
    return (
        f"{tracking_prefix}{tracking_sequence:06d}",
        f"{registration_prefix}{registration_sequence:06d}",
    )

@app.route('/citizen/submit-complaint', methods=['GET', 'POST'])
def submit_complaint():
    if request.method == 'POST':
        category = request.form.get('category', '').strip()
        subcategory = request.form.get('subcategory', '').strip()
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        submitter_name = request.form.get('submitter_name', '').strip()
        submitter_phone = request.form.get('submitter_phone', '').strip()
        submitter_email = request.form.get('submitter_email', '').strip()
        panchayat_id = request.form.get('panchayat_id', type=int)
        if not panchayat_id and g.user:
            panchayat_id = g.user['panchayat_id']
        citizen_user = g.user if g.user and g.user['role'] == 'citizen' else get_guest_citizen()
        location_address = request.form.get('location_address', '').strip()
        latitude = request.form.get('latitude', type=float)
        longitude = request.form.get('longitude', type=float)
        voice_recorded = 1 if request.form.get('voice_recorded') == 'true' else 0

        if (
            category not in OFFLINE_SUBCATEGORIES
            or subcategory not in OFFLINE_SUBCATEGORIES[category]
        ):
            flash('Select a valid complaint category and subcategory.', 'danger')
            return redirect(url_for('submit_complaint'))
        if not title or not description or not panchayat_id:
            flash("Please fill in all mandatory fields (Category, Title, Description, and Gram Panchayat).", "danger")
            return redirect(url_for('submit_complaint'))

        # Mandatory photo and video uploads
        photo_upload = request.files.get('photo')
        video_upload = request.files.get('video')
        if not photo_upload or not photo_upload.filename:
            flash("Photo evidence is required. Please upload a JPG, JPEG, PNG, WebP, or PDF file (max 10 MB).", "danger")
            return redirect(url_for('submit_complaint'))
        if not video_upload or not video_upload.filename:
            flash(f"Video evidence is required. Please upload an MP4, MOV, or WebM video (max {Config.COMPLAINT_VIDEO_MAX_MB} MB).", "danger")
            return redirect(url_for('submit_complaint'))

        photo_meta = None
        video_meta = None
        try:
            photo_meta = save_complaint_photo_with_metadata(photo_upload)
            video_meta = save_complaint_video(video_upload)
        except ValueError as error:
            if photo_meta:
                cleanup_upload(os.path.join(app.config['UPLOAD_FOLDER'], photo_meta['stored_filename']))
            if video_meta:
                cleanup_upload(os.path.join(app.config['UPLOAD_FOLDER'], video_meta['stored_filename']))
            flash(str(error), "danger")
            return redirect(url_for('submit_complaint'))
        photo_filename = photo_meta['stored_filename']

        # AI Classification & Urgency detection
        ai_res = classify_complaint_ai(title, description, category)

        g.db.execute("BEGIN IMMEDIATE")
        cursor = g.db.cursor()
        try:
            tracking_id, registration_number = next_complaint_identifiers(cursor, panchayat_id)
        except ValueError:
            g.db.rollback()
            cleanup_upload(os.path.join(app.config['UPLOAD_FOLDER'], photo_meta['stored_filename']))
            cleanup_upload(os.path.join(app.config['UPLOAD_FOLDER'], video_meta['stored_filename']))
            flash("Select a valid Gram Panchayat with a registered district.", "danger")
            return redirect(url_for('submit_complaint'))

        # Assign officer for the panchayat if available
        cursor.execute("SELECT id FROM users WHERE role = 'officer' AND panchayat_id = ? LIMIT 1", (panchayat_id,))
        officer = cursor.fetchone()
        assigned_officer_id = officer[0] if officer else None
        initial_status = 'Assigned' if assigned_officer_id else 'Pending'

        is_registered_citizen = bool(g.user and g.user['role'] == 'citizen')

        cursor.execute("""
            INSERT INTO complaints (
                tracking_id, citizen_id, panchayat_id, category, subcategory, title, description,
                voice_recorded, status, urgency, ai_predicted_category, ai_confidence, ai_priority_score,
                ai_summary, location_address, latitude, longitude, photo_url, assigned_officer_id,
                submitter_name, submitter_phone, submitter_email, registration_number
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            tracking_id, citizen_user['id'], panchayat_id, category, subcategory, title, description,
            voice_recorded, initial_status, ai_res['urgency'], ai_res['category'], ai_res['confidence'],
            ai_res['priority_score'], ai_res['summary'], location_address, latitude, longitude,
            photo_filename, assigned_officer_id, submitter_name or None, submitter_phone or None,
            submitter_email or None, registration_number
        ))
        complaint_id = cursor.lastrowid

        cursor.executemany("""
            INSERT INTO complaint_evidence (
                complaint_id, evidence_type, stored_filename, original_filename, content_type, file_size
            ) VALUES (?, ?, ?, ?, ?, ?)
        """, [
            (
                complaint_id, 'photo', photo_meta['stored_filename'],
                photo_meta['original_filename'], photo_meta['content_type'], photo_meta['file_size']
            ),
            (
                complaint_id, 'video', video_meta['stored_filename'],
                video_meta['original_filename'], video_meta['content_type'], video_meta['file_size']
            ),
        ])
        complaint = cursor.execute(
            "SELECT created_at FROM complaints WHERE id = ?",
            (complaint_id,)
        ).fetchone()

        # Insert first audit log entry
        cursor.execute("""
            INSERT INTO complaint_logs (complaint_id, action_by_user_id, old_status, new_status, notes)
            VALUES (?, ?, NULL, ?, ?)
        """, (complaint_id, citizen_user['id'], initial_status, f"Grievance submitted via SmartGram Portal. AI Urgency: {ai_res['urgency']} (Priority: {ai_res['priority_score']})."))

        email_notification_id = email_service.create_complaint_notification(
            cursor,
            complaint_id,
            citizen_user['id'],
            citizen_user['email'] if is_registered_citizen else None,
        )
        g.db.commit()

        try:
            persist_complaint_image_analysis(
                g.db.cursor(), complaint_id, tracking_id, photo_filename,
                title, description, category
            )
            g.db.commit()
        except sqlite3.Error as error:
            g.db.rollback()
            app.logger.error(
                "Unable to save AI image analysis for complaint %s: %s",
                tracking_id, error
            )

        send_complaint_registration_email(email_notification_id)

        if officer:
            officer_record = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (officer['id'],)).fetchone()
            queue_email_notification(
                f'complaint:{complaint_id}:assigned:{officer_record["id"]}',
                'COMPLAINT_ASSIGNED', officer_record,
                title=f'New complaint assigned: {tracking_id}',
                description=f'A new {subcategory} complaint has been assigned to your Gram Panchayat.',
                related_type='complaint', related_id=complaint_id, status=initial_status,
                link=url_for('officer_complaint_detail', complaint_id=complaint_id, _external=True),
            )

        # Send notifications
        notification_service.notify_complaint_submission(
            citizen_user=g.user if g.user and g.user['role'] == 'citizen' else None,
            complaint_id=complaint_id,
            tracking_id=tracking_id,
            panchayat_id=panchayat_id,
            category=category,
            title=title
        )

        email_notification = g.db.execute("""
            SELECT delivery_status, error_message, sent_at
            FROM complaint_email_notifications WHERE id = ?
        """, (email_notification_id,)).fetchone()
        return render_template(
            'citizen/complaint_confirmation.html',
            complaint={
                'id': complaint_id,
                'tracking_id': tracking_id,
                'registration_number': registration_number,
                'created_at': complaint['created_at'],
            },
            email_notification=email_notification,
        )

    return render_template(
        'citizen/submit_complaint.html',
        video_max_mb=Config.COMPLAINT_VIDEO_MAX_MB,
    )

@app.route('/complaint/<int:complaint_id>')
@login_required
def view_complaint(complaint_id):
    cursor = g.db.cursor()
    cursor.execute("""
        SELECT c.*, p.name as panchayat_name, p.district as panchayat_district,
               u.name as citizen_name, u.phone as citizen_phone, u.email as citizen_email,
               off.name as officer_name,
               original.tracking_id AS duplicate_original_tracking_id
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        JOIN users u ON c.citizen_id = u.id
        LEFT JOIN users off ON c.assigned_officer_id = off.id
        LEFT JOIN complaints original ON original.id = c.duplicate_of_complaint_id
        WHERE c.id = ?
    """, (complaint_id,))
    complaint = cursor.fetchone()

    if not complaint:
        flash("Grievance record not found.", "danger")
        return redirect(url_for('index'))

    # Access control: Citizens can only see their own complaints, Officers can only see their Panchayat's complaints, Admin sees all
    if g.user['role'] == 'citizen' and complaint['citizen_id'] != g.user['id']:
        flash("Access denied: You can only view your own complaints.", "danger")
        return redirect(url_for('citizen_dashboard'))
    elif g.user['role'] == 'officer' and complaint['panchayat_id'] != g.user['panchayat_id']:
        flash("Access denied: This complaint is assigned to another Gram Panchayat.", "danger")
        return redirect(url_for('officer_dashboard'))

    # Fetch audit logs
    cursor.execute("""
        SELECT cl.*, u.name as action_by_name, u.role as action_by_role
        FROM complaint_logs cl
        JOIN users u ON cl.action_by_user_id = u.id
        WHERE cl.complaint_id = ?
        ORDER BY cl.created_at ASC
    """, (complaint_id,))
    logs = cursor.fetchall()

    cursor.execute("""
        SELECT id, content_type, file_size
        FROM complaint_attachments
        WHERE complaint_id = ?
        ORDER BY id ASC
    """, (complaint_id,))
    offline_attachments = cursor.fetchall()
    evidence_items = cursor.execute("""
        SELECT id, evidence_type, original_filename, content_type, file_size, created_at
        FROM complaint_evidence
        WHERE complaint_id = ?
        ORDER BY id ASC
    """, (complaint_id,)).fetchall()
    image_analysis = cursor.execute("""
        SELECT * FROM complaint_image_analyses
        WHERE complaint_id = ?
    """, (complaint_id,)).fetchone()
    repair_evidence = cursor.execute("""
        SELECT r.*, u.name AS officer_name
        FROM repair_evidence r JOIN users u ON u.id = r.officer_id
        WHERE r.complaint_id = ? ORDER BY r.created_at DESC
    """, (complaint_id,)).fetchall()
    repair_materials_by_evidence = load_repair_materials_map(complaint_id)
    escalations = cursor.execute("""
        SELECT e.*, off.name AS officer_name, d.name AS district_officer_name
        FROM complaint_escalations e
        LEFT JOIN users off ON off.id = e.gp_officer_id
        LEFT JOIN users d ON d.id = e.district_officer_id
        WHERE e.complaint_id = ?
        ORDER BY e.created_at DESC
    """, (complaint_id,)).fetchall()
    history = cursor.execute("""
        SELECT h.*, u.name AS actor_name, u.role AS actor_role
        FROM complaint_history h
        LEFT JOIN users u ON u.id = h.actor_id
        WHERE h.complaint_id = ?
        ORDER BY h.created_at ASC, h.id ASC
    """, (complaint_id,)).fetchall()
    district_audit = cursor.execute("""
        SELECT a.*, u.name AS district_officer_name
        FROM district_action_audit a
        JOIN users u ON u.id = a.district_officer_id
        WHERE a.complaint_id = ?
        ORDER BY a.created_at DESC, a.id DESC
    """, (complaint_id,)).fetchall()
    duplicate_report = cursor.execute("""
        SELECT r.*, original.tracking_id AS original_tracking_id
        FROM duplicate_reports r
        JOIN complaints original ON original.id = r.original_complaint_id
        WHERE r.duplicate_complaint_id = ? AND r.citizen_id = ?
        ORDER BY r.created_at DESC, r.id DESC
        LIMIT 1
    """, (complaint_id, g.user['id'])).fetchone()

    return render_template(
        'citizen/track_complaint.html',
        complaint=complaint,
        image_analysis=image_analysis,
        logs=logs,
        offline_attachments=offline_attachments,
        evidence_items=evidence_items,
        duplicate_report=duplicate_report,
        repair_evidence=repair_evidence,
        repair_materials_by_evidence=repair_materials_by_evidence,
        escalations=escalations,
        history=history,
        district_audit=district_audit,
        escalation_reasons=ESCALATION_REASONS,
    )


@app.route('/citizen/complaint/<int:complaint_id>/verify', methods=['POST'])
@role_required('citizen')
def citizen_verify_complaint(complaint_id):
    complaint = g.db.execute("""
        SELECT c.*, u.email AS citizen_email, off.id AS officer_id, off.email AS officer_email
        FROM complaints c
        JOIN users u ON u.id = c.citizen_id
        LEFT JOIN users off ON off.id = c.assigned_officer_id
        WHERE c.id = ? AND c.citizen_id = ?
    """, (complaint_id, g.user['id'])).fetchone()
    if not complaint:
        abort(404)
    if accountability_status(complaint) not in {'Resolved', 'Awaiting Citizen Verification'}:
        flash('Citizen verification is available after the officer submits repair completion.', 'warning')
        return redirect(url_for('view_complaint', complaint_id=complaint_id))

    action = request.form.get('action', '').strip()
    if action == 'resolved':
        g.db.execute("UPDATE complaints SET workflow_status = 'Resolved', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (complaint_id,))
        write_complaint_history(complaint_id, g.user['id'], 'Citizen Confirmed Resolution', accountability_status(complaint), 'Resolved', 'Citizen confirmed the reported problem was resolved.')
        g.db.commit()
        if complaint['officer_id']:
            officer_recipient = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (complaint['officer_id'],)).fetchone()
            queue_email_notification(
                f'complaint:{complaint_id}:citizen-verified', 'COMPLAINT_VERIFIED', officer_recipient,
                title=f'Repair verified: {complaint["tracking_id"]}',
                description='The citizen confirmed that the reported problem was resolved.',
                related_type='complaint', related_id=complaint_id, status='Resolved',
                link=url_for('officer_complaint_detail', complaint_id=complaint_id, _external=True),
            )
        flash('Thank you. The complaint has been confirmed as resolved.', 'success')
    elif action == 'reopen':
        reason = request.form.get('reopening_reason', '').strip()
        explanation = request.form.get('explanation', '').strip()
        incident_date = request.form.get('incident_date', '').strip()
        if not reason or not explanation or not incident_date:
            flash('Provide the reopening reason, explanation and date.', 'warning')
            return redirect(url_for('view_complaint', complaint_id=complaint_id))
        try:
            date.fromisoformat(incident_date)
        except ValueError:
            flash('Enter a valid reopening date.', 'warning')
            return redirect(url_for('view_complaint', complaint_id=complaint_id))
        try:
            evidence = save_accountability_photo(request.files.get('evidence'), 'reopen') if request.files.get('evidence') else None
        except ValueError as error:
            flash(str(error), 'warning')
            return redirect(url_for('view_complaint', complaint_id=complaint_id))
        old_status = accountability_status(complaint)
        g.db.execute("""
            INSERT INTO complaint_reopenings (
                complaint_id, citizen_id, reopening_reason, explanation,
                evidence_filename, evidence_content_type, incident_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (complaint_id, g.user['id'], reason, explanation,
              evidence['filename'] if evidence else None,
              evidence['content_type'] if evidence else None, incident_date))
        g.db.execute("UPDATE complaints SET workflow_status = 'Reopened', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (complaint_id,))
        write_complaint_history(complaint_id, g.user['id'], 'Complaint Reopened', old_status, 'Reopened', explanation)
        g.db.commit()
        if complaint['officer_id']:
            notification_service.send_notification(complaint['officer_id'], 'Complaint Reopened', f"Citizen reopened complaint {complaint['tracking_id']}: {reason}", f'/officer/complaint/{complaint_id}', 'warning')
            officer_recipient = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (complaint['officer_id'],)).fetchone()
            queue_email_notification(
                f'complaint:{complaint_id}:reopened:{g.db.execute("SELECT id FROM complaint_reopenings WHERE complaint_id = ? ORDER BY id DESC LIMIT 1", (complaint_id,)).fetchone()["id"]}',
                'RECURRING_COMPLAINT', officer_recipient,
                title=f'Recurring complaint reported: {complaint["tracking_id"]}',
                description=f'The citizen reported that the problem has returned and reopened the complaint. {reason}',
                related_type='complaint', related_id=complaint_id, status='Reopened', reason=reason,
                link=url_for('officer_complaint_detail', complaint_id=complaint_id, _external=True),
            )
        flash('Complaint reopened and sent back to the Gram Panchayat officer.', 'success')
    else:
        flash('Select a valid citizen verification action.', 'warning')
    return redirect(url_for('view_complaint', complaint_id=complaint_id))


def _create_officer_escalation(complaint, reason_category, detailed_explanation, photo_meta, video_meta):
    existing = g.db.execute(
        "SELECT id FROM complaint_escalations WHERE complaint_id = ? AND status NOT IN ('Closed', 'Rejected')",
        (complaint['id'],),
    ).fetchone()
    if existing:
        return None, 'This complaint already has an active District Officer escalation.'

    d_slug = district_slug(complaint['district'])
    district_officer = g.db.execute("""
        SELECT id, name, email FROM users
        WHERE role = 'district_officer' AND account_status = 'active'
          AND district_officer_district_id = ?
        ORDER BY id
        LIMIT 1
    """, (d_slug,)).fetchone()
    if not district_officer:
        return None, 'No active District Officer is assigned to this complaint district yet.'
    next_id = g.db.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM complaint_escalations").fetchone()[0]
    tracking_id = f'ESC-{datetime.now().year}-{next_id:06d}'
    combined_reason = f'{reason_category}: {detailed_explanation}' if reason_category and detailed_explanation else (reason_category or detailed_explanation)
    old_status = accountability_status(complaint)

    g.db.execute("""
        INSERT INTO complaint_escalations (
            complaint_id, citizen_id, gp_officer_id, district_officer_id,
            escalation_tracking_id, escalation_reason, reason_category,
            detailed_explanation, evidence_photo_filename, evidence_photo_content_type,
            evidence_video_filename, evidence_video_content_type
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        complaint['id'], g.user['id'], complaint['officer_id'],
        district_officer['id'] if district_officer else None,
        tracking_id, combined_reason, reason_category, detailed_explanation,
        photo_meta['filename'] if photo_meta else None,
        photo_meta['content_type'] if photo_meta else None,
        video_meta['filename'] if video_meta else None,
        video_meta['content_type'] if video_meta else None,
    ))
    g.db.execute(
        "UPDATE complaints SET workflow_status = 'Escalated', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (complaint['id'],),
    )
    write_complaint_history(
        complaint['id'], g.user['id'], 'District Escalation Created',
        old_status, 'Escalated', f'{tracking_id}: {combined_reason}',
    )
    g.db.commit()

    # Notify GP Officer when citizen escalates the complaint
    if complaint['officer_id']:
        notification_service.send_notification(
            complaint['officer_id'],
            'Complaint Escalated to District Officer',
            f'Citizen filed escalation {tracking_id} on complaint {complaint["tracking_id"]}: {reason_category}',
            f'/officer/complaint/{complaint["id"]}',
            'warning',
        )
        officer_recipient = g.db.execute(
            'SELECT id, name, email FROM users WHERE id = ?', (complaint['officer_id'],)
        ).fetchone()
        queue_email_notification(
            f'complaint:{complaint["id"]}:officer-escalated:{tracking_id}',
            'COMPLAINT_ESCALATED', officer_recipient,
            title=f'Escalation filed against complaint {complaint["tracking_id"]}',
            description=f'A citizen escalated complaint {complaint["tracking_id"]} ({tracking_id}). Reason: {reason_category}. {detailed_explanation}',
            related_type='complaint', related_id=complaint['id'], status='Escalated',
            reason=combined_reason,
            link=url_for('officer_complaint_detail', complaint_id=complaint['id'], _external=True),
        )

    # Notify District Officer when a new escalation arrives
    if district_officer:
        notification_service.send_notification(
            district_officer['id'],
            'District Complaint Escalation',
            f'Escalation {tracking_id} on complaint {complaint["tracking_id"]} requires investigation.',
            f'/district/complaints/{complaint["id"]}',
            'warning',
        )
        queue_email_notification(
            f'complaint:{complaint["id"]}:escalated:{tracking_id}',
            'COMPLAINT_ESCALATED', district_officer,
            title=f'District review required: {complaint["tracking_id"]} ({tracking_id})',
            description=f'A citizen reported an unresolved issue / officer complaint. Reason: {reason_category}. {detailed_explanation}',
            related_type='complaint', related_id=complaint['id'], status='Escalated',
            reason=combined_reason,
            link=url_for('district_complaint_detail', complaint_id=complaint['id'], _external=True),
        )

    return tracking_id, None


@app.route('/citizen/report-officer', methods=['GET', 'POST'])
@role_required('citizen')
def citizen_report_officer():
    my_complaints = g.db.execute("""
        SELECT c.id, c.tracking_id, c.title, c.category, c.status, c.workflow_status,
               c.assigned_officer_id, c.panchayat_id, p.name AS panchayat_name, p.district,
               off.id AS officer_id, off.name AS officer_name,
               (SELECT e.escalation_tracking_id FROM complaint_escalations e
                WHERE e.complaint_id = c.id AND e.status NOT IN ('Closed', 'Rejected')
                ORDER BY e.created_at DESC LIMIT 1) AS active_escalation_id
        FROM complaints c
        JOIN panchayats p ON p.id = c.panchayat_id
        LEFT JOIN users off ON off.id = c.assigned_officer_id
        WHERE c.citizen_id = ? AND c.status != 'DUPLICATE'
        ORDER BY c.created_at DESC
    """, (g.user['id'],)).fetchall()

    my_escalations = g.db.execute("""
        SELECT e.*, c.tracking_id, c.title, c.workflow_status,
               off.name AS officer_name, p.name AS panchayat_name, p.district
        FROM complaint_escalations e
        JOIN complaints c ON c.id = e.complaint_id
        JOIN panchayats p ON p.id = c.panchayat_id
        LEFT JOIN users off ON off.id = e.gp_officer_id
        WHERE e.citizen_id = ?
        ORDER BY e.created_at DESC
    """, (g.user['id'],)).fetchall()

    selected_complaint_id = request.args.get('complaint_id', type=int)

    if request.method == 'POST':
        complaint_id = request.form.get('complaint_id', type=int)
        reason_category = request.form.get('reason_category', '').strip()
        detailed_explanation = request.form.get('detailed_explanation', '').strip()

        complaint = g.db.execute("""
            SELECT c.*, p.district, off.id AS officer_id
            FROM complaints c
            JOIN panchayats p ON p.id = c.panchayat_id
            LEFT JOIN users off ON off.id = c.assigned_officer_id
            WHERE c.id = ? AND c.citizen_id = ? AND c.status != 'DUPLICATE'
        """, (complaint_id, g.user['id'])).fetchone() if complaint_id else None
        if not complaint:
            flash('Select one of your own valid complaints to report an officer.', 'danger')
            return redirect(url_for('citizen_report_officer'))
        if reason_category not in ESCALATION_REASONS:
            flash('Select a valid reason for reporting the officer.', 'warning')
            return redirect(url_for('citizen_report_officer', complaint_id=complaint_id))
        if not detailed_explanation or len(detailed_explanation) < 10:
            flash('Provide a detailed explanation (at least 10 characters).', 'warning')
            return redirect(url_for('citizen_report_officer', complaint_id=complaint_id))

        photo_meta = video_meta = None
        try:
            photo_meta = save_accountability_photo(request.files.get('evidence_photo'), 'escalation_photo')
            video_meta = save_accountability_video(request.files.get('evidence_video'), 'escalation_video')
        except ValueError as error:
            cleanup_accountability_files(photo_meta, video_meta)
            flash(str(error), 'warning')
            return redirect(url_for('citizen_report_officer', complaint_id=complaint_id))
        if not photo_meta or not video_meta:
            cleanup_accountability_files(photo_meta, video_meta)
            flash('Fresh mandatory photo and video evidence are required to report an officer.', 'warning')
            return redirect(url_for('citizen_report_officer', complaint_id=complaint_id))

        tracking_id, err = _create_officer_escalation(
            complaint, reason_category, detailed_explanation, photo_meta, video_meta
        )
        if err:
            cleanup_accountability_files(photo_meta, video_meta)
            flash(err, 'warning')
            return redirect(url_for('citizen_report_officer', complaint_id=complaint_id))

        flash(f'Officer complaint escalated to the District Officer. Escalation Tracking ID: {tracking_id}', 'success')
        return redirect(url_for('view_complaint', complaint_id=complaint_id))

    return render_template(
        'citizen/report_officer.html',
        my_complaints=my_complaints,
        my_escalations=my_escalations,
        escalation_reasons=ESCALATION_REASONS,
        selected_complaint_id=selected_complaint_id,
        video_max_mb=Config.COMPLAINT_VIDEO_MAX_MB,
    )


@app.route('/citizen/complaint/<int:complaint_id>/escalate', methods=['POST'])
@role_required('citizen')
def citizen_escalate_complaint(complaint_id):
    complaint = g.db.execute("""
        SELECT c.*, p.district, off.id AS officer_id
        FROM complaints c JOIN panchayats p ON p.id = c.panchayat_id
        LEFT JOIN users off ON off.id = c.assigned_officer_id
        WHERE c.id = ? AND c.citizen_id = ?
    """, (complaint_id, g.user['id'])).fetchone()
    if not complaint:
        abort(404)
    reason_category = request.form.get('reason_category', '').strip()
    detailed_explanation = request.form.get('detailed_explanation', '').strip() or request.form.get('escalation_reason', '').strip()
    if reason_category and reason_category not in ESCALATION_REASONS:
        flash('Select a valid escalation reason.', 'warning')
        return redirect(url_for('view_complaint', complaint_id=complaint_id))
    if not reason_category:
        reason_category = ESCALATION_REASONS[0]
    if not detailed_explanation:
        flash('Provide a detailed explanation for District Officer escalation.', 'warning')
        return redirect(url_for('view_complaint', complaint_id=complaint_id))

    photo_meta = video_meta = None
    try:
        photo_meta = save_accountability_photo(request.files.get('evidence_photo'), 'escalation_photo')
        video_meta = save_accountability_video(request.files.get('evidence_video'), 'escalation_video')
    except ValueError as error:
        cleanup_accountability_files(photo_meta, video_meta)
        flash(str(error), 'warning')
        return redirect(url_for('view_complaint', complaint_id=complaint_id))
    if not photo_meta or not video_meta:
        cleanup_accountability_files(photo_meta, video_meta)
        flash('Fresh mandatory photo and video evidence are required when escalating to the District Officer.', 'warning')
        return redirect(url_for('view_complaint', complaint_id=complaint_id))

    tracking_id, err = _create_officer_escalation(
        complaint, reason_category, detailed_explanation, photo_meta, video_meta
    )
    if err:
        cleanup_accountability_files(photo_meta, video_meta)
        flash(err, 'warning')
        return redirect(url_for('view_complaint', complaint_id=complaint_id))
    flash(f'Complaint escalated successfully. Escalation Tracking ID: {tracking_id}', 'success')
    return redirect(url_for('view_complaint', complaint_id=complaint_id))


@app.route('/complaint/<int:complaint_id>/accountability-file/<path:filename>')
@login_required
def accountability_file(complaint_id, filename):
    complaint = g.db.execute("""
        SELECT c.citizen_id, c.panchayat_id, c.assigned_officer_id, p.district
        FROM complaints c
        JOIN panchayats p ON p.id = c.panchayat_id
        WHERE c.id = ?
    """, (complaint_id,)).fetchone()
    if not complaint:
        abort(404)
    allowed = g.user['role'] == 'admin' or complaint['citizen_id'] == g.user['id'] or complaint['assigned_officer_id'] == g.user['id']
    if g.user['role'] == 'officer' and complaint['panchayat_id'] == g.user['panchayat_id']:
        allowed = True
    if g.user['role'] == 'district_officer':
        if not g.user['district_officer_district_id'] or g.user['district_officer_district_id'] == district_slug(complaint['district']):
            allowed = True
    if not allowed or os.path.basename(filename) != filename:
        abort(403)
    destination = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    if not os.path.isfile(destination):
        abort(404)
    return send_file(destination, as_attachment=False)


def duplicate_report_form_context(complaint):
    cursor = g.db.cursor()
    original_complaints = cursor.execute("""
        SELECT c.id, c.tracking_id, c.title, c.category, c.created_at
        FROM complaints c
        WHERE c.panchayat_id = ?
          AND c.id != ?
          AND c.status != 'DUPLICATE'
          AND c.duplicate_of_complaint_id IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM duplicate_reports r
              WHERE r.duplicate_complaint_id = ?
                AND r.original_complaint_id = c.id
          )
        ORDER BY c.created_at DESC, c.id DESC
        LIMIT 100
    """, (complaint['panchayat_id'], complaint['id'], complaint['id'])).fetchall()
    pending_report = cursor.execute("""
        SELECT id FROM duplicate_reports
        WHERE duplicate_complaint_id = ? AND report_status = 'PENDING'
    """, (complaint['id'],)).fetchone()
    previous_report = cursor.execute("""
        SELECT r.*, original.tracking_id AS original_tracking_id
        FROM duplicate_reports r
        JOIN complaints original ON original.id = r.original_complaint_id
        WHERE r.duplicate_complaint_id = ? AND r.citizen_id = ?
        ORDER BY r.created_at DESC, r.id DESC
        LIMIT 1
    """, (complaint['id'], g.user['id'])).fetchone()
    return original_complaints, bool(pending_report), previous_report


@app.route('/complaint/<int:complaint_id>/duplicate-report', methods=['GET', 'POST'])
@role_required('citizen')
def report_duplicate_complaint(complaint_id):
    complaint = g.db.execute("""
        SELECT c.id, c.tracking_id, c.panchayat_id, c.status,
               c.duplicate_of_complaint_id, p.name AS panchayat_name
        FROM complaints c
        JOIN panchayats p ON p.id = c.panchayat_id
        WHERE c.id = ? AND c.citizen_id = ?
    """, (complaint_id, g.user['id'])).fetchone()
    if not complaint:
        abort(404)
    if complaint['status'] == 'DUPLICATE' or complaint['duplicate_of_complaint_id']:
        flash('This complaint has already been marked as a duplicate.', 'warning')
        return redirect(url_for('view_complaint', complaint_id=complaint_id))

    original_complaints, pending_report, previous_report = duplicate_report_form_context(complaint)
    if request.method == 'POST':
        original_id_raw = request.form.get('original_complaint_id', '').strip()
        original_tracking_id = request.form.get('original_tracking_id', '').strip()
        reason = request.form.get('reason', '').strip()
        explanation = request.form.get('explanation', '').strip()

        if not original_id_raw and not original_tracking_id:
            flash('Select or enter the original complaint Tracking ID.', 'warning')
            return render_template(
                'citizen/report_duplicate.html',
                complaint=complaint,
                original_complaints=original_complaints,
                pending_report=pending_report,
                previous_report=previous_report,
            )
        if original_tracking_id and len(original_tracking_id) > 100:
            flash('The original Tracking ID is invalid.', 'warning')
            return render_template(
                'citizen/report_duplicate.html',
                complaint=complaint,
                original_complaints=original_complaints,
                pending_report=pending_report,
                previous_report=previous_report,
            )
        if not reason or len(reason) > 1000:
            flash('Provide a reason of up to 1,000 characters.', 'warning')
            return render_template(
                'citizen/report_duplicate.html',
                complaint=complaint,
                original_complaints=original_complaints,
                pending_report=pending_report,
                previous_report=previous_report,
            )
        if len(explanation) > 5000:
            flash('Supporting explanation cannot exceed 5,000 characters.', 'warning')
            return render_template(
                'citizen/report_duplicate.html',
                complaint=complaint,
                original_complaints=original_complaints,
                pending_report=pending_report,
                previous_report=previous_report,
            )

        selected_original_id = None
        if original_id_raw:
            try:
                selected_original_id = int(original_id_raw)
            except ValueError:
                flash('Select a valid original complaint.', 'warning')
                return render_template(
                    'citizen/report_duplicate.html',
                    complaint=complaint,
                    original_complaints=original_complaints,
                    pending_report=pending_report,
                    previous_report=previous_report,
                )
            if selected_original_id < 1:
                flash('Select a valid original complaint.', 'warning')
                return render_template(
                    'citizen/report_duplicate.html',
                    complaint=complaint,
                    original_complaints=original_complaints,
                    pending_report=pending_report,
                    previous_report=previous_report,
                )

        g.db.execute('BEGIN IMMEDIATE')
        try:
            current_complaint = g.db.execute("""
                SELECT id, tracking_id, panchayat_id, status, duplicate_of_complaint_id
                FROM complaints
                WHERE id = ? AND citizen_id = ?
            """, (complaint_id, g.user['id'])).fetchone()
            if (
                not current_complaint
                or current_complaint['status'] == 'DUPLICATE'
                or current_complaint['duplicate_of_complaint_id']
            ):
                g.db.rollback()
                flash('This complaint is not eligible for a duplicate report.', 'warning')
                return redirect(url_for('view_complaint', complaint_id=complaint_id))

            if g.db.execute("""
                SELECT 1 FROM duplicate_reports
                WHERE duplicate_complaint_id = ? AND report_status = 'PENDING'
            """, (complaint_id,)).fetchone():
                g.db.rollback()
                flash('A duplicate report for this complaint is already awaiting officer review.', 'warning')
                return redirect(url_for('view_complaint', complaint_id=complaint_id))

            original_by_id = None
            if selected_original_id is not None:
                original_by_id = g.db.execute("""
                    SELECT id, tracking_id FROM complaints
                    WHERE id = ? AND panchayat_id = ?
                      AND status != 'DUPLICATE' AND duplicate_of_complaint_id IS NULL
                """, (selected_original_id, current_complaint['panchayat_id'])).fetchone()
                if not original_by_id:
                    g.db.rollback()
                    flash('The original complaint must be eligible and belong to the same Gram Panchayat.', 'warning')
                    return redirect(url_for('report_duplicate_complaint', complaint_id=complaint_id))

            original_by_tracking = None
            if original_tracking_id:
                original_by_tracking = g.db.execute("""
                    SELECT id, tracking_id FROM complaints
                    WHERE tracking_id = ? COLLATE NOCASE
                      AND panchayat_id = ?
                      AND status != 'DUPLICATE'
                      AND duplicate_of_complaint_id IS NULL
                """, (original_tracking_id, current_complaint['panchayat_id'])).fetchone()
                if not original_by_tracking:
                    g.db.rollback()
                    flash('The original Tracking ID was not found among eligible complaints in your Gram Panchayat.', 'warning')
                    return redirect(url_for('report_duplicate_complaint', complaint_id=complaint_id))

            if (
                original_by_id and original_by_tracking
                and original_by_id['id'] != original_by_tracking['id']
            ):
                g.db.rollback()
                flash('The selected complaint and entered Tracking ID do not match.', 'warning')
                return redirect(url_for('report_duplicate_complaint', complaint_id=complaint_id))

            original = original_by_id or original_by_tracking
            if not original or original['id'] == current_complaint['id']:
                g.db.rollback()
                flash('A complaint cannot be reported as a duplicate of itself.', 'warning')
                return redirect(url_for('report_duplicate_complaint', complaint_id=complaint_id))

            if g.db.execute("""
                SELECT 1 FROM duplicate_reports
                WHERE duplicate_complaint_id = ? AND original_complaint_id = ?
            """, (complaint_id, original['id'])).fetchone():
                g.db.rollback()
                flash('This complaint pair has already been reported.', 'warning')
                return redirect(url_for('report_duplicate_complaint', complaint_id=complaint_id))

            recent_reports = g.db.execute("""
                SELECT COUNT(*) FROM duplicate_reports
                WHERE citizen_id = ? AND created_at >= datetime('now', '-1 hour')
            """, (g.user['id'],)).fetchone()[0]
            if recent_reports >= 5:
                g.db.rollback()
                flash('You have reached the duplicate-report limit. Please try again later.', 'warning')
                return redirect(url_for('view_complaint', complaint_id=complaint_id))

            cursor = g.db.execute(f"""
                INSERT INTO duplicate_reports (
                    duplicate_complaint_id, original_complaint_id, citizen_id,
                    reason, explanation, report_status
                ) VALUES (?, ?, ?, ?, ?, 'PENDING')
            """, (
                complaint_id, original['id'], g.user['id'], reason,
                explanation or None,
            ))
            g.db.execute("""
                INSERT INTO complaint_logs (
                    complaint_id, action_by_user_id, old_status, new_status, notes
                ) VALUES (?, ?, ?, ?, ?)
            """, (
                complaint_id, g.user['id'], current_complaint['status'],
                current_complaint['status'],
                f"Duplicate report submitted for {original['tracking_id']}: {reason}",
            ))
            g.db.commit()
        except sqlite3.IntegrityError:
            g.db.rollback()
            flash('A report for this complaint is already pending or has already been submitted for this pair.', 'warning')
            return redirect(url_for('view_complaint', complaint_id=complaint_id))

        flash(
            'Your duplicate complaint report has been submitted successfully. The officer will review your request.',
            'success',
        )
        return redirect(url_for('view_complaint', complaint_id=complaint_id))

    return render_template(
        'citizen/report_duplicate.html',
        complaint=complaint,
        original_complaints=original_complaints,
        pending_report=pending_report,
        previous_report=previous_report,
    )


@app.route('/complaint/<int:complaint_id>/rate', methods=['POST'])
@role_required('citizen')
def rate_complaint(complaint_id):
    rating = request.form.get('rating', type=int)
    feedback = request.form.get('feedback', '').strip()

    if rating is None or rating < 1 or rating > 5:
        flash("Please provide a valid rating between 1 and 5 stars.", "warning")
        return redirect(url_for('view_complaint', complaint_id=complaint_id))

    cursor = g.db.cursor()
    cursor.execute("SELECT * FROM complaints WHERE id = ? AND citizen_id = ?", (complaint_id, g.user['id']))
    complaint = cursor.fetchone()

    if not complaint:
        flash("Complaint not found or unauthorized.", "danger")
        return redirect(url_for('citizen_dashboard'))

    cursor.execute("""
        UPDATE complaints
        SET citizen_rating = ?, citizen_feedback = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (rating, feedback, complaint_id))
    g.db.commit()

    flash("Thank you for submitting your feedback and resolution rating!", "success")
    return redirect(url_for('view_complaint', complaint_id=complaint_id))


@app.route('/project/<int:project_id>/feedback', methods=['POST'])
def submit_project_feedback(project_id):
    rating = request.form.get('rating', type=int)
    comment = request.form.get('comment', '').strip()

    if rating is None or rating < 1 or rating > 5:
        flash("Please provide a valid rating between 1 and 5.", "warning")
        return redirect(url_for('public_budget'))

    cursor = g.db.cursor()
    citizen_user = g.user if g.user and g.user['role'] == 'citizen' else get_guest_citizen()
    cursor.execute("""
        INSERT INTO citizen_inspections_feedback (project_id, citizen_id, rating, comment)
        VALUES (?, ?, ?, ?)
    """, (project_id, citizen_user['id'], rating, comment))
    g.db.commit()

    flash("Your public inspection feedback has been recorded. Thank you for participating in village governance!", "success")
    return redirect(url_for('public_budget'))

# -------------------------------------------------------------
# Officer Routes (Scoped to Officer's Gram Panchayat)
# -------------------------------------------------------------
@app.route('/officer/dashboard')
@role_required('officer')
def officer_dashboard():
    panchayat_id = g.user['panchayat_id']
    cursor = g.db.cursor()

    # Panchayat details
    cursor.execute("SELECT * FROM panchayats WHERE id = ?", (panchayat_id,))
    panchayat = cursor.fetchone()

    # Complaints KPI
    total_active_complaints = cursor.execute("""
        SELECT COUNT(*) FROM complaints
        WHERE panchayat_id = ? AND status != 'DUPLICATE'
    """, (panchayat_id,)).fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM complaints WHERE panchayat_id = ? AND status IN ('Pending', 'Assigned')", (panchayat_id,))
    pending_complaints = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM complaints WHERE panchayat_id = ? AND status = 'In Progress'", (panchayat_id,))
    in_progress = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM complaints WHERE panchayat_id = ? AND status = 'Resolved'", (panchayat_id,))
    resolved_complaints = cursor.fetchone()[0]

    duplicate_complaints = cursor.execute("""
        SELECT COUNT(*) FROM complaints
        WHERE panchayat_id = ? AND status = 'DUPLICATE'
    """, (panchayat_id,)).fetchone()[0]
    pending_duplicate_reviews = cursor.execute("""
        SELECT COUNT(*)
        FROM duplicate_reports r
        JOIN complaints c ON c.id = r.duplicate_complaint_id
        WHERE c.panchayat_id = ? AND r.report_status = 'PENDING'
    """, (panchayat_id,)).fetchone()[0]

    # Urgency breakdown
    cursor.execute("""
        SELECT urgency, COUNT(*) FROM complaints
        WHERE panchayat_id = ? AND status != 'DUPLICATE'
        GROUP BY urgency
    """, (panchayat_id,))
    urgency_counts = dict(cursor.fetchall())

    pending_duplicate_reports = cursor.execute("""
        SELECT r.id, r.reason, r.created_at,
               duplicate.tracking_id AS duplicate_tracking_id,
               original.tracking_id AS original_tracking_id,
               duplicate.category, u.name AS citizen_name
        FROM duplicate_reports r
        JOIN complaints duplicate ON duplicate.id = r.duplicate_complaint_id
        JOIN complaints original ON original.id = r.original_complaint_id
        JOIN users u ON u.id = r.citizen_id
        WHERE duplicate.panchayat_id = ?
          AND original.panchayat_id = duplicate.panchayat_id
          AND r.report_status = 'PENDING'
        ORDER BY r.created_at ASC, r.id ASC
        LIMIT 5
    """, (panchayat_id,)).fetchall()

    # High priority or pending complaints
    cursor.execute("""
        SELECT c.*, u.name as citizen_name, u.phone as citizen_phone,
               ia.status AS image_analysis_status,
               ia.detected_issue AS ai_detected_issue,
               ia.severity AS ai_severity,
               ia.verification_status AS ai_verification_status
        FROM complaints c
        JOIN users u ON c.citizen_id = u.id
        LEFT JOIN complaint_image_analyses ia ON ia.complaint_id = c.id
        WHERE c.panchayat_id = ? AND c.status != 'DUPLICATE'
        ORDER BY CASE c.urgency WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 WHEN 'Medium' THEN 3 ELSE 4 END, c.created_at DESC
        LIMIT 6
    """, (panchayat_id,))
    priority_complaints = cursor.fetchall()

    # Ongoing projects in this Panchayat
    cursor.execute("""
        SELECT * FROM development_projects
        WHERE panchayat_id = ?
        ORDER BY progress_percent DESC
        LIMIT 4
    """, (panchayat_id,))
    projects = cursor.fetchall()

    # Pending AI development suggestions count
    cursor.execute("SELECT COUNT(*) FROM ai_development_suggestions WHERE panchayat_id = ? AND status = 'Pending'", (panchayat_id,))
    ai_suggestions_count = cursor.fetchone()[0]

    # Rejected budget bills for this officer
    rejected_bills = g.db.execute("""
        SELECT b.*, u.name AS verifier_name
        FROM budget_bill_submissions b
        LEFT JOIN users u ON u.id = b.verifier_id
        WHERE b.panchayat_id = ?
          AND b.submitted_by_officer_id = ?
          AND b.status IN ('Rejected', 'Needs Correction')
          AND COALESCE(b.is_deleted, 0) = 0
        ORDER BY COALESCE(b.verified_at, b.updated_at) DESC, b.id DESC
    """, (panchayat_id, g.user['id'])).fetchall()

    return render_template(
        'officer/dashboard.html',
        panchayat=panchayat,
        total_active_complaints=total_active_complaints,
        pending_complaints=pending_complaints,
        in_progress=in_progress,
        resolved_complaints=resolved_complaints,
        duplicate_complaints=duplicate_complaints,
        pending_duplicate_reviews=pending_duplicate_reviews,
        urgency_counts=urgency_counts,
        pending_duplicate_reports=pending_duplicate_reports,
        priority_complaints=priority_complaints,
        projects=projects,
        ai_suggestions_count=ai_suggestions_count,
        rejected_bills=rejected_bills,
    )


def _bill_upload_metadata(upload, prefix, allowed_extensions):
    saved = save_officer_upload(upload, prefix, allowed_extensions)
    if not saved:
        return None, 'No file was uploaded.'
    return saved, None


def _bill_auto_validation(panchayat_id, project_name, amount, payment_type, transaction_id, uploads):
    results = []
    has_review = False

    project = g.db.execute("""
        SELECT sanctioned_amount, expenditure_amount
        FROM development_projects
        WHERE panchayat_id = ? AND LOWER(project_name) = LOWER(?)
        ORDER BY id DESC LIMIT 1
    """, (panchayat_id, project_name)).fetchone()
    if project:
        remaining = max(float(project['sanctioned_amount']) - float(project['expenditure_amount']), 0)
        if amount > remaining:
            results.append({'check': 'Amount consistency', 'status': 'FAIL', 'message': 'Amount exceeds the remaining amount recorded for the matching project.'})
        else:
            results.append({'check': 'Amount consistency', 'status': 'PASS', 'message': 'Amount is within the matching project balance.'})
    else:
        has_review = True
        results.append({'check': 'Amount consistency', 'status': 'REVIEW', 'message': 'No exact project match was found; verifier must compare with the sanction and project records.'})

    if payment_type in {'UPI', 'NEFT', 'RTGS'} and not transaction_id:
        results.append({'check': 'Transaction ID / UTR', 'status': 'FAIL', 'message': 'Transaction ID / UTR is required for online payments.'})
    else:
        results.append({'check': 'Transaction ID / UTR', 'status': 'PASS', 'message': 'Payment-type transaction identifier rule passed.'})

    for label, upload in uploads.items():
        if upload:
            results.append({'check': f'{label} readability', 'status': 'PASS', 'message': 'File signature and format were validated; human review is still required.'})
        elif label == 'Work completion photo':
            has_review = True
            results.append({'check': label, 'status': 'REVIEW', 'message': 'No work completion photo was supplied.'})
        else:
            results.append({'check': label, 'status': 'FAIL', 'message': 'Required supporting document is missing.'})

    status = 'FAIL' if any(item['status'] == 'FAIL' for item in results) else ('REVIEW' if has_review else 'PASS')
    return status, results


def _write_bill_audit(bill_id, action, from_status, to_status, actor_id, remarks=None, verifier_id=None, ai_analysis_result=None):
    g.db.execute("""
        INSERT INTO budget_bill_verification_audit (
            bill_id, action, from_status, to_status, actor_id, verifier_id, remarks, ai_analysis_result
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (bill_id, action, from_status, to_status, actor_id, verifier_id, remarks, ai_analysis_result))


def _record_bill_document_version(bill_id, document_type, meta, officer_id, resubmission_number=0):
    if not meta or not meta.get('stored_filename'):
        return
    existing_same = g.db.execute("""
        SELECT 1 FROM budget_bill_document_versions
        WHERE bill_id = ? AND document_type = ? AND stored_filename = ?
    """, (bill_id, document_type, meta['stored_filename'])).fetchone()
    if existing_same:
        return
    next_version = g.db.execute("""
        SELECT COALESCE(MAX(version_number), 0) + 1
        FROM budget_bill_document_versions
        WHERE bill_id = ? AND document_type = ?
    """, (bill_id, document_type)).fetchone()[0]
    g.db.execute("""
        INSERT INTO budget_bill_document_versions (
            bill_id, document_type, version_number, original_filename,
            stored_filename, content_type, uploaded_by_officer_id, resubmission_number
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        bill_id, document_type, next_version,
        meta.get('original_filename') or meta['stored_filename'],
        meta['stored_filename'],
        meta.get('content_type') or 'application/octet-stream',
        officer_id, resubmission_number,
    ))


def _bill_for_user(bill_id, user):
    conditions = ['b.id = ?']
    params = [bill_id]
    if user['role'] == 'district_officer':
        assigned_district = g.db.execute(
            'SELECT name FROM districts WHERE id = ? AND active = 1',
            (user['district_officer_district_id'],),
        ).fetchone()
        if not assigned_district:
            return None
        conditions.append('p.district = ?')
        params.append(assigned_district['name'])
    elif user['role'] != 'admin':
        conditions.append('b.panchayat_id = ?')
        params.append(user['panchayat_id'])
    return g.db.execute(f"""
        SELECT b.*, p.name AS panchayat_name, u.name AS submitter_name,
               v.name AS verifier_name
        FROM budget_bill_submissions b
        JOIN panchayats p ON p.id = b.panchayat_id
        JOIN users u ON u.id = b.submitted_by_officer_id
        LEFT JOIN users v ON v.id = b.verifier_id
        WHERE {' AND '.join(conditions)}
    """, params).fetchone()


def _district_officers_for_panchayat(panchayat_id):
    panchayat = g.db.execute(
        'SELECT district FROM panchayats WHERE id = ?', (panchayat_id,)
    ).fetchone()
    if not panchayat or not panchayat['district']:
        return []
    return g.db.execute("""
        SELECT u.id, u.name, u.email
        FROM users u
        WHERE u.role = 'district_officer'
          AND u.account_status = 'active'
          AND u.district_officer_district_id = ?
        ORDER BY u.id
    """, (district_slug(panchayat['district']),)).fetchall()


@app.route('/officer/bill-verification', methods=['GET', 'POST'])
@role_required('officer')
def officer_bill_verification():
    panchayat = g.db.execute('SELECT * FROM panchayats WHERE id = ?', (g.user['panchayat_id'],)).fetchone()
    if not panchayat:
        flash('Your officer account is not assigned to a Gram Panchayat.', 'danger')
        return redirect(url_for('officer_dashboard'))

    if request.method == 'POST':
        bill_number = request.form.get('bill_number', '').strip()
        project_name = request.form.get('project_name', '').strip()
        vendor_name = request.form.get('vendor_name', '').strip()
        payment_type = request.form.get('payment_type', '').strip()
        transaction_id = request.form.get('transaction_id', '').strip() or None
        transaction_date = request.form.get('transaction_date', '').strip()
        invoice_number = request.form.get('invoice_number', '').strip() or None
        officer_remarks = request.form.get('officer_remarks', '').strip() or None
        amount_text = request.form.get('transaction_amount', '').strip()
        try:
            transaction_amount = float(amount_text)
        except (TypeError, ValueError):
            transaction_amount = 0

        required = [bill_number, project_name, vendor_name, payment_type, transaction_date, amount_text]
        if not all(required):
            flash('Bill number, project, vendor, payment type, date and amount are required.', 'warning')
            return redirect(url_for('officer_bill_verification'))
        if payment_type not in budget_bill_payment_types:
            flash('Select a valid payment type.', 'warning')
            return redirect(url_for('officer_bill_verification'))
        if not math.isfinite(transaction_amount) or transaction_amount <= 0 or transaction_amount > 1000000000:
            flash('Enter a valid transaction amount.', 'warning')
            return redirect(url_for('officer_bill_verification'))
        try:
            date.fromisoformat(transaction_date)
        except ValueError:
            flash('Enter a valid transaction date.', 'warning')
            return redirect(url_for('officer_bill_verification'))
        if payment_type in {'UPI', 'NEFT', 'RTGS'} and not transaction_id:
            flash('Transaction ID / UTR is mandatory for online payments.', 'warning')
            return redirect(url_for('officer_bill_verification'))

        duplicate_bill = g.db.execute("""
            SELECT 1 FROM budget_bill_submissions
            WHERE panchayat_id = ? AND LOWER(bill_number) = LOWER(?)
        """, (panchayat['id'], bill_number)).fetchone()
        duplicate_transaction = g.db.execute(
            'SELECT 1 FROM budget_bill_submissions WHERE transaction_id = ?', (transaction_id,)
        ).fetchone() if transaction_id else None
        if duplicate_bill:
            flash('A bill with this number has already been submitted for this Gram Panchayat.', 'warning')
            return redirect(url_for('officer_bill_verification'))
        if duplicate_transaction:
            flash('A bill with this transaction ID / UTR has already been submitted.', 'warning')
            return redirect(url_for('officer_bill_verification'))

        saved_files = []
        try:
            document_extensions = {'.pdf', '.jpg', '.jpeg', '.png', '.webp'}
            receipt_upload = request.files.get('receipt') or request.files.get('original_bill')
            original_bill, error = _bill_upload_metadata(receipt_upload, 'budget_receipt', document_extensions)
            if error:
                raise ValueError('Original receipt is required and must be a readable PDF or image.')
            saved_files.append(original_bill['stored_filename'])
            vendor_invoice, _ = _bill_upload_metadata(
                request.files.get('vendor_invoice'), 'budget_invoice', document_extensions
            )
            if vendor_invoice:
                saved_files.append(vendor_invoice['stored_filename'])
            bank_proof, _ = _bill_upload_metadata(
                request.files.get('bank_payment_proof'), 'budget_bank', document_extensions
            )
            cash_voucher, _ = _bill_upload_metadata(
                request.files.get('cash_payment_voucher'), 'budget_cash', document_extensions
            )
            legacy_payment_proof, _ = _bill_upload_metadata(
                request.files.get('payment_proof'), 'budget_payment', document_extensions
            )
            for upload in (bank_proof, cash_voucher, legacy_payment_proof):
                if upload:
                    saved_files.append(upload['stored_filename'])
            if payment_type in {'UPI', 'NEFT', 'RTGS'} and not (bank_proof or legacy_payment_proof):
                raise ValueError('Bank payment proof is required for online payments.')
            if payment_type == 'Cash' and not (cash_voucher or legacy_payment_proof):
                raise ValueError('Cash payment voucher is required for cash payments.')
            payment_evidence = bank_proof or cash_voucher or legacy_payment_proof
            work_photo, error = _bill_upload_metadata(
                request.files.get('work_completion_photo'), 'budget_work', {'.jpg', '.jpeg', '.png', '.webp'}
            )
            if error:
                work_photo = None
            elif work_photo:
                saved_files.append(work_photo['stored_filename'])
            supporting_video = save_complaint_video(request.files.get('supporting_video'))
            if supporting_video:
                saved_files.append(supporting_video['stored_filename'])

            auto_status, auto_results = _bill_auto_validation(
                panchayat['id'], project_name, transaction_amount, payment_type, transaction_id,
                {
                    'Original receipt': original_bill, 'Vendor invoice': vendor_invoice,
                    'Bank payment proof': bank_proof if payment_type in {'UPI', 'NEFT', 'RTGS'} else None,
                    'Cash payment voucher': cash_voucher if payment_type == 'Cash' else None,
                    'Work completion photo': work_photo,
                },
            )
            entered_values = {
                'bill_number': bill_number, 'invoice_number': invoice_number,
                'vendor_name': vendor_name, 'transaction_date': transaction_date,
                'transaction_amount': transaction_amount, 'payment_type': payment_type,
                'transaction_id': transaction_id,
            }
            analysis_paths = {
                label: os.path.join(app.config['UPLOAD_FOLDER'], upload['stored_filename'])
                for label, upload in {
                    'receipt': original_bill, 'vendor_invoice': vendor_invoice,
                    'bank_payment_proof': bank_proof, 'cash_payment_voucher': cash_voucher,
                }.items() if upload
            }
            duplicate_findings = [
                'No duplicate bill number found at submission time.',
                'No duplicate transaction reference found at submission time.' if transaction_id else 'No transaction reference was supplied for this payment type.',
            ]
            ai_report = analyze_budget_receipt_documents(
                analysis_paths, entered_values, duplicate_findings,
                tracking_id=f'BILL-{bill_number}',
            )
            g.db.execute('BEGIN IMMEDIATE')
            cursor = g.db.execute(f"""
                INSERT INTO budget_bill_submissions (
                    bill_number, project_name, panchayat_id, vendor_name, payment_type,
                    transaction_id, transaction_date, transaction_amount, invoice_number,
                    original_bill_filename, original_bill_stored_filename, original_bill_content_type,
                    payment_proof_filename, payment_proof_stored_filename, payment_proof_content_type,
                    work_completion_photo_filename, work_completion_photo_stored_filename, work_completion_photo_content_type,
                    officer_remarks, submitted_by_officer_id, auto_validation_status, auto_validation_results,
                    receipt_filename, receipt_stored_filename, receipt_content_type,
                    vendor_invoice_filename, vendor_invoice_stored_filename, vendor_invoice_content_type,
                    bank_payment_proof_filename, bank_payment_proof_stored_filename, bank_payment_proof_content_type,
                    cash_payment_voucher_filename, cash_payment_voucher_stored_filename, cash_payment_voucher_content_type,
                    supporting_video_filename, supporting_video_stored_filename, supporting_video_content_type,
                    ai_analysis_results, ai_analysis_status, ai_confidence, ai_analyzed_at, ai_model_name
                ) VALUES ({', '.join('?' for _ in range(42))})
            """, (
                bill_number, project_name, panchayat['id'], vendor_name, payment_type,
                transaction_id, transaction_date, transaction_amount, invoice_number,
                original_bill['original_filename'], original_bill['stored_filename'], original_bill['content_type'],
                payment_evidence['original_filename'] if payment_evidence else None,
                payment_evidence['stored_filename'] if payment_evidence else None,
                payment_evidence['content_type'] if payment_evidence else None,
                work_photo['original_filename'] if work_photo else None,
                work_photo['stored_filename'] if work_photo else None,
                work_photo['content_type'] if work_photo else None,
                officer_remarks, g.user['id'], auto_status, json.dumps(auto_results),
                original_bill['original_filename'], original_bill['stored_filename'], original_bill['content_type'],
                vendor_invoice['original_filename'] if vendor_invoice else None,
                vendor_invoice['stored_filename'] if vendor_invoice else None,
                vendor_invoice['content_type'] if vendor_invoice else None,
                bank_proof['original_filename'] if bank_proof else None,
                bank_proof['stored_filename'] if bank_proof else None,
                bank_proof['content_type'] if bank_proof else None,
                cash_voucher['original_filename'] if cash_voucher else None,
                cash_voucher['stored_filename'] if cash_voucher else None,
                cash_voucher['content_type'] if cash_voucher else None,
                supporting_video['original_filename'] if supporting_video else None,
                supporting_video['stored_filename'] if supporting_video else None,
                supporting_video['content_type'] if supporting_video else None,
                json.dumps(ai_report), ai_report['analysis_status'], ai_report['confidence_score'],
                ai_report['analyzed_at'], ai_report['model_name'],
            ))
            _write_bill_audit(cursor.lastrowid, 'Submitted', None, 'Submitted', g.user['id'], officer_remarks, ai_analysis_result=json.dumps(ai_report))
            bill_id = cursor.lastrowid
            for doc_type, doc_meta in (
                ('receipt', original_bill),
                ('vendor_invoice', vendor_invoice),
                ('bank_payment_proof', bank_proof),
                ('cash_payment_voucher', cash_voucher),
                ('work_completion_photo', work_photo),
                ('supporting_video', supporting_video),
            ):
                if doc_meta:
                    _record_bill_document_version(bill_id, doc_type, doc_meta, g.user['id'], resubmission_number=0)
            g.db.commit()
        except Exception as error:
            if g.db.in_transaction:
                g.db.rollback()
            for filename in saved_files:
                cleanup_officer_upload(filename)
            flash(str(error), 'danger')
            return redirect(url_for('officer_bill_verification'))

        for district_officer in _district_officers_for_panchayat(panchayat['id']):
            notification_service.send_notification(
                user_id=district_officer['id'],
                title=f'New budget bill requires verification: {bill_number}',
                message=f'A new bill from {panchayat["name"]} was submitted for District Officer verification.',
                link=url_for('verify_bill_detail', bill_id=bill_id),
                notification_type='bill', recipient_role='district_officer',
                related_record_id=bill_id, related_record_type='budget_bill',
                event_key=f'budget-bill:{bill_id}:submitted:inapp:district:{district_officer["id"]}',
            )
            queue_email_notification(
                f'budget-bill:{bill_id}:submitted:district:{district_officer["id"]}',
                'BUDGET_RECEIPT_SUBMITTED', district_officer,
                title=f'New budget bill requires verification: {bill_number}',
                description=f'A new budget bill from {panchayat["name"]} is awaiting District Officer review.',
                related_type='budget_transaction', related_id=bill_id, status='Submitted',
                link=url_for('verify_bill_detail', bill_id=bill_id, _external=True),
            )

        for administrator in g.db.execute("SELECT id, name, email FROM users WHERE role = 'admin' AND account_status = 'active'").fetchall():
            notification_service.send_notification(
                user_id=administrator['id'],
                title=f'New Budget Bill: {bill_number}',
                message=f'Budget bill {bill_number} for {project_name} (₹{transaction_amount:,.2f}) was submitted for verification.',
                link=url_for('verify_bill_detail', bill_id=bill_id),
                notification_type='bill',
                recipient_role='admin',
                related_record_id=bill_id,
                related_record_type='budget_bill',
                event_key=f'budget-bill:{bill_id}:submitted:inapp:admin:{administrator["id"]}',
            )
            queue_email_notification(
                f'budget-bill:{bill_id}:submitted:admin:{administrator["id"]}',
                'BUDGET_RECEIPT_SUBMITTED', administrator,
                title=f'Budget receipt submitted: {bill_number}',
                description='A budget receipt and supporting evidence were submitted for verification.',
                related_type='budget_transaction', related_id=bill_id, status='Submitted',
                link=url_for('verify_bill_detail', bill_id=bill_id, _external=True),
            )
        flash('Bill submitted for verification. Automatic checks do not determine whether a payment is genuine.', 'success')
        return redirect(url_for('officer_bill_verification'))

    records = g.db.execute("""
        SELECT b.*, p.name AS panchayat_name
        FROM budget_bill_submissions b JOIN panchayats p ON p.id = b.panchayat_id
        WHERE b.panchayat_id = ? AND COALESCE(b.is_deleted, 0) = 0
        ORDER BY b.created_at DESC, b.id DESC
    """, (panchayat['id'],)).fetchall()
    return render_template(
        'officer/bill_verification.html', panchayat=panchayat, records=records,
        payment_types=budget_bill_payment_types,
    )


@app.route('/officer/bill-verification/<int:bill_id>/edit', methods=['GET', 'POST'])
@role_required('officer')
def officer_edit_rejected_bill(bill_id):
    panchayat = g.db.execute('SELECT * FROM panchayats WHERE id = ?', (g.user['panchayat_id'],)).fetchone()
    if not panchayat:
        flash('Your officer account is not assigned to a Gram Panchayat.', 'danger')
        return redirect(url_for('officer_dashboard'))

    bill = g.db.execute("""
        SELECT * FROM budget_bill_submissions
        WHERE id = ? AND panchayat_id = ? AND submitted_by_officer_id = ? AND COALESCE(is_deleted, 0) = 0
    """, (bill_id, panchayat['id'], g.user['id'])).fetchone()
    if not bill:
        abort(404)
    if bill['status'] not in {'Rejected', 'Needs Correction'}:
        flash('Only rejected or correction-requested bills can be edited and resubmitted.', 'warning')
        return redirect(url_for('officer_bill_verification'))

    if request.method == 'POST':
        bill_number = request.form.get('bill_number', '').strip()
        project_name = request.form.get('project_name', '').strip()
        vendor_name = request.form.get('vendor_name', '').strip()
        payment_type = request.form.get('payment_type', '').strip()
        transaction_id = request.form.get('transaction_id', '').strip() or None
        transaction_date = request.form.get('transaction_date', '').strip()
        invoice_number = request.form.get('invoice_number', '').strip() or None
        officer_remarks = request.form.get('officer_remarks', '').strip() or None
        correction_remarks = request.form.get('correction_remarks', '').strip()
        amount_text = request.form.get('transaction_amount', '').strip()
        try:
            transaction_amount = float(amount_text)
        except (TypeError, ValueError):
            transaction_amount = 0

        if not all([bill_number, project_name, vendor_name, payment_type, transaction_date, amount_text]):
            flash('Bill number, project, vendor, payment type, date and amount are required.', 'warning')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))
        if not correction_remarks:
            flash('Please explain the corrections made before resubmitting.', 'warning')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))
        if payment_type not in budget_bill_payment_types:
            flash('Select a valid payment type.', 'warning')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))
        if not math.isfinite(transaction_amount) or transaction_amount <= 0 or transaction_amount > 1000000000:
            flash('Enter a valid transaction amount.', 'warning')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))
        try:
            date.fromisoformat(transaction_date)
        except ValueError:
            flash('Enter a valid transaction date.', 'warning')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))
        if payment_type in {'UPI', 'NEFT', 'RTGS'} and not transaction_id:
            flash('Transaction ID / UTR is mandatory for online payments.', 'warning')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))

        duplicate_bill = g.db.execute("""
            SELECT 1 FROM budget_bill_submissions
            WHERE panchayat_id = ? AND LOWER(bill_number) = LOWER(?) AND id != ?
        """, (panchayat['id'], bill_number, bill_id)).fetchone()
        duplicate_transaction = g.db.execute(
            'SELECT 1 FROM budget_bill_submissions WHERE transaction_id = ? AND id != ?',
            (transaction_id, bill_id),
        ).fetchone() if transaction_id else None
        if duplicate_bill:
            flash('A bill with this number has already been submitted for this Gram Panchayat.', 'warning')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))
        if duplicate_transaction:
            flash('A bill with this transaction ID / UTR has already been submitted.', 'warning')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))

        newly_saved_files = []
        try:
            document_extensions = {'.pdf', '.jpg', '.jpeg', '.png', '.webp'}

            def pick_or_keep(field_names, prefix, allowed_ext, existing_orig, existing_stored, existing_ct):
                upload_obj = None
                for fname in field_names:
                    candidate = request.files.get(fname)
                    if candidate and candidate.filename:
                        upload_obj = candidate
                        break
                if upload_obj:
                    meta, err = _bill_upload_metadata(upload_obj, prefix, allowed_ext)
                    if err:
                        raise ValueError(err)
                    newly_saved_files.append(meta['stored_filename'])
                    return meta
                if existing_stored:
                    return {
                        'original_filename': existing_orig,
                        'stored_filename': existing_stored,
                        'content_type': existing_ct,
                    }
                return None

            original_bill = pick_or_keep(
                ('receipt', 'original_bill'), 'budget_receipt', document_extensions,
                bill['receipt_filename'] or bill['original_bill_filename'],
                bill['receipt_stored_filename'] or bill['original_bill_stored_filename'],
                bill['receipt_content_type'] or bill['original_bill_content_type'],
            )
            if not original_bill:
                raise ValueError('Original receipt is required.')

            vendor_invoice = pick_or_keep(
                ('vendor_invoice',), 'budget_invoice', document_extensions,
                bill['vendor_invoice_filename'], bill['vendor_invoice_stored_filename'], bill['vendor_invoice_content_type'],
            )
            bank_proof = pick_or_keep(
                ('bank_payment_proof',), 'budget_bank', document_extensions,
                bill['bank_payment_proof_filename'], bill['bank_payment_proof_stored_filename'], bill['bank_payment_proof_content_type'],
            )
            cash_voucher = pick_or_keep(
                ('cash_payment_voucher',), 'budget_cash', document_extensions,
                bill['cash_payment_voucher_filename'], bill['cash_payment_voucher_stored_filename'], bill['cash_payment_voucher_content_type'],
            )
            work_photo = pick_or_keep(
                ('work_completion_photo',), 'budget_work', {'.jpg', '.jpeg', '.png', '.webp'},
                bill['work_completion_photo_filename'], bill['work_completion_photo_stored_filename'], bill['work_completion_photo_content_type'],
            )
            supporting_video_upload = request.files.get('supporting_video')
            if supporting_video_upload and supporting_video_upload.filename:
                supporting_video = save_complaint_video(supporting_video_upload)
                newly_saved_files.append(supporting_video['stored_filename'])
            elif bill['supporting_video_stored_filename']:
                supporting_video = {
                    'original_filename': bill['supporting_video_filename'],
                    'stored_filename': bill['supporting_video_stored_filename'],
                    'content_type': bill['supporting_video_content_type'],
                }
            else:
                supporting_video = None

            if payment_type in {'UPI', 'NEFT', 'RTGS'} and not (bank_proof or bill['payment_proof_stored_filename']):
                raise ValueError('Bank payment proof is required for online payments.')
            if payment_type == 'Cash' and not (cash_voucher or bill['payment_proof_stored_filename']):
                raise ValueError('Cash payment voucher is required for cash payments.')
            payment_evidence = bank_proof or cash_voucher or (
                {
                    'original_filename': bill['payment_proof_filename'],
                    'stored_filename': bill['payment_proof_stored_filename'],
                    'content_type': bill['payment_proof_content_type'],
                } if bill['payment_proof_stored_filename'] else None
            )

            auto_status, auto_results = _bill_auto_validation(
                panchayat['id'], project_name, transaction_amount, payment_type, transaction_id,
                {
                    'Original receipt': original_bill, 'Vendor invoice': vendor_invoice,
                    'Bank payment proof': bank_proof if payment_type in {'UPI', 'NEFT', 'RTGS'} else None,
                    'Cash payment voucher': cash_voucher if payment_type == 'Cash' else None,
                    'Work completion photo': work_photo,
                },
            )
            entered_values = {
                'bill_number': bill_number, 'invoice_number': invoice_number,
                'vendor_name': vendor_name, 'transaction_date': transaction_date,
                'transaction_amount': transaction_amount, 'payment_type': payment_type,
                'transaction_id': transaction_id,
            }
            analysis_paths = {
                label: os.path.join(app.config['UPLOAD_FOLDER'], upload['stored_filename'])
                for label, upload in {
                    'receipt': original_bill, 'vendor_invoice': vendor_invoice,
                    'bank_payment_proof': bank_proof, 'cash_payment_voucher': cash_voucher,
                }.items() if upload
            }
            duplicate_findings = [
                'No duplicate bill number found at resubmission time.',
                'No duplicate transaction reference found at resubmission time.' if transaction_id else 'No transaction reference was supplied for this payment type.',
            ]
            ai_report = analyze_budget_receipt_documents(
                analysis_paths, entered_values, duplicate_findings,
                tracking_id=f'BILL-{bill_number}',
            )
            new_resub_count = int(bill['resubmission_count'] or 0) + 1
            prev_reason = bill['verifier_remarks'] or bill['previous_rejection_reason']
            prev_rejected_at = bill['verified_at'] or bill['previous_rejected_at']

            g.db.execute('BEGIN IMMEDIATE')
            updated = g.db.execute("""
                UPDATE budget_bill_submissions
                SET bill_number = ?, project_name = ?, vendor_name = ?, payment_type = ?,
                    transaction_id = ?, transaction_date = ?, transaction_amount = ?, invoice_number = ?,
                    original_bill_filename = ?, original_bill_stored_filename = ?, original_bill_content_type = ?,
                    payment_proof_filename = ?, payment_proof_stored_filename = ?, payment_proof_content_type = ?,
                    work_completion_photo_filename = ?, work_completion_photo_stored_filename = ?, work_completion_photo_content_type = ?,
                    officer_remarks = ?, auto_validation_status = ?, auto_validation_results = ?,
                    receipt_filename = ?, receipt_stored_filename = ?, receipt_content_type = ?,
                    vendor_invoice_filename = ?, vendor_invoice_stored_filename = ?, vendor_invoice_content_type = ?,
                    bank_payment_proof_filename = ?, bank_payment_proof_stored_filename = ?, bank_payment_proof_content_type = ?,
                    cash_payment_voucher_filename = ?, cash_payment_voucher_stored_filename = ?, cash_payment_voucher_content_type = ?,
                    ai_analysis_results = ?, ai_analysis_status = ?, ai_confidence = ?, ai_analyzed_at = ?, ai_model_name = ?,
                    supporting_video_filename = ?, supporting_video_stored_filename = ?, supporting_video_content_type = ?,
                    status = 'Submitted',
                    verifier_id = NULL, verified_at = NULL, verifier_remarks = NULL,
                    verification_reference = NULL, verification_checklist = NULL,
                    previous_rejection_reason = ?, previous_rejected_at = ?,
                    correction_remarks = ?, resubmission_count = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status IN ('Rejected', 'Needs Correction') AND COALESCE(is_deleted, 0) = 0
            """, (
                bill_number, project_name, vendor_name, payment_type,
                transaction_id, transaction_date, transaction_amount, invoice_number,
                original_bill['original_filename'], original_bill['stored_filename'], original_bill['content_type'],
                payment_evidence['original_filename'] if payment_evidence else None,
                payment_evidence['stored_filename'] if payment_evidence else None,
                payment_evidence['content_type'] if payment_evidence else None,
                work_photo['original_filename'] if work_photo else None,
                work_photo['stored_filename'] if work_photo else None,
                work_photo['content_type'] if work_photo else None,
                officer_remarks, auto_status, json.dumps(auto_results),
                original_bill['original_filename'], original_bill['stored_filename'], original_bill['content_type'],
                vendor_invoice['original_filename'] if vendor_invoice else None,
                vendor_invoice['stored_filename'] if vendor_invoice else None,
                vendor_invoice['content_type'] if vendor_invoice else None,
                bank_proof['original_filename'] if bank_proof else None,
                bank_proof['stored_filename'] if bank_proof else None,
                bank_proof['content_type'] if bank_proof else None,
                cash_voucher['original_filename'] if cash_voucher else None,
                cash_voucher['stored_filename'] if cash_voucher else None,
                cash_voucher['content_type'] if cash_voucher else None,
                json.dumps(ai_report), ai_report['analysis_status'], ai_report['confidence_score'],
                ai_report['analyzed_at'], ai_report['model_name'],
                supporting_video['original_filename'] if supporting_video else None,
                supporting_video['stored_filename'] if supporting_video else None,
                supporting_video['content_type'] if supporting_video else None,
                prev_reason, prev_rejected_at, correction_remarks, new_resub_count, bill_id,
            )).rowcount
            if updated != 1:
                raise RuntimeError('Bill status changed before resubmission could be saved.')
            # Preserve any existing document version before recording newly replaced files
            for doc_type, old_orig, old_stored, old_ct, new_meta in (
                ('receipt', bill['receipt_filename'] or bill['original_bill_filename'], bill['receipt_stored_filename'] or bill['original_bill_stored_filename'], bill['receipt_content_type'] or bill['original_bill_content_type'], original_bill),
                ('vendor_invoice', bill['vendor_invoice_filename'], bill['vendor_invoice_stored_filename'], bill['vendor_invoice_content_type'], vendor_invoice),
                ('bank_payment_proof', bill['bank_payment_proof_filename'], bill['bank_payment_proof_stored_filename'], bill['bank_payment_proof_content_type'], bank_proof),
                ('cash_payment_voucher', bill['cash_payment_voucher_filename'], bill['cash_payment_voucher_stored_filename'], bill['cash_payment_voucher_content_type'], cash_voucher),
                ('work_completion_photo', bill['work_completion_photo_filename'], bill['work_completion_photo_stored_filename'], bill['work_completion_photo_content_type'], work_photo),
                ('supporting_video', bill['supporting_video_filename'], bill['supporting_video_stored_filename'], bill['supporting_video_content_type'], supporting_video),
            ):
                if old_stored:
                    _record_bill_document_version(bill_id, doc_type, {
                        'original_filename': old_orig or old_stored,
                        'stored_filename': old_stored,
                        'content_type': old_ct or 'application/octet-stream',
                    }, bill['submitted_by_officer_id'], resubmission_number=int(bill['resubmission_count'] or 0))
                if new_meta and new_meta['stored_filename'] != old_stored:
                    _record_bill_document_version(bill_id, doc_type, new_meta, g.user['id'], resubmission_number=new_resub_count)
            _write_bill_audit(
                bill_id, 'Submitted', bill['status'], 'Submitted', g.user['id'],
                f'Resubmitted same bill #{bill["bill_number"]} (round {new_resub_count}): {correction_remarks}',
                ai_analysis_result=json.dumps(ai_report),
            )
            g.db.commit()
        except Exception as error:
            if g.db.in_transaction:
                g.db.rollback()
            for filename in newly_saved_files:
                cleanup_officer_upload(filename)
            flash(str(error), 'danger')
            return redirect(url_for('officer_edit_rejected_bill', bill_id=bill_id))

        for administrator in g.db.execute("SELECT id, name, email FROM users WHERE role = 'admin' AND account_status = 'active'").fetchall():
            notification_service.send_notification(
                user_id=administrator['id'],
                title=f'Resubmitted Budget Bill: {bill_number}',
                message=f'Officer resubmitted rejected bill {bill_number} (Round #{new_resub_count}). Corrections: {correction_remarks[:100]}',
                link=url_for('verify_bill_detail', bill_id=bill_id),
                notification_type='bill',
                recipient_role='admin',
                related_record_id=bill_id,
                related_record_type='budget_bill',
                event_key=f'budget-bill:{bill_id}:resubmitted:{new_resub_count}:inapp:admin:{administrator["id"]}',
            )
            queue_email_notification(
                f'budget-bill:{bill_id}:resubmitted:{new_resub_count}:admin:{administrator["id"]}',
                'BUDGET_RECEIPT_SUBMITTED', administrator,
                title=f'Rejected budget bill resubmitted: {bill_number}',
                description=f'Officer resubmitted bill {bill_number} with corrections: {correction_remarks}',
                related_type='budget_transaction', related_id=bill_id, status='Submitted',
                link=url_for('verify_bill_detail', bill_id=bill_id, _external=True),
            )
        for district_officer in _district_officers_for_panchayat(panchayat['id']):
            notification_service.send_notification(
                user_id=district_officer['id'],
                title=f'Corrected bill resubmitted: {bill_number}',
                message=f'Bill {bill_number} was corrected and resubmitted for District Officer review.',
                link=url_for('verify_bill_detail', bill_id=bill_id),
                notification_type='bill', recipient_role='district_officer',
                related_record_id=bill_id, related_record_type='budget_bill',
                event_key=f'budget-bill:{bill_id}:resubmitted:{new_resub_count}:inapp:district:{district_officer["id"]}',
            )
            queue_email_notification(
                f'budget-bill:{bill_id}:resubmitted:{new_resub_count}:district:{district_officer["id"]}',
                'BUDGET_RECEIPT_SUBMITTED', district_officer,
                title=f'Corrected bill resubmitted: {bill_number}',
                description=f'Bill {bill_number} was corrected and resubmitted for District Officer review.',
                related_type='budget_transaction', related_id=bill_id, status='Submitted',
                link=url_for('verify_bill_detail', bill_id=bill_id, _external=True),
            )
        flash(f'Bill {bill_number} updated and resubmitted for District Officer verification.', 'success')
        return redirect(url_for('officer_dashboard'))

    return render_template(
        'officer/bill_edit.html',
        panchayat=panchayat,
        bill=bill,
        payment_types=budget_bill_payment_types,
    )


@app.route('/officer/bill-verification/<int:bill_id>/delete', methods=['POST'])
@role_required('officer')
def officer_delete_rejected_bill(bill_id):
    bill = g.db.execute("""
        SELECT * FROM budget_bill_submissions
        WHERE id = ? AND panchayat_id = ? AND submitted_by_officer_id = ? AND COALESCE(is_deleted, 0) = 0
    """, (bill_id, g.user['panchayat_id'], g.user['id'])).fetchone()
    if not bill:
        abort(404)
    if bill['status'] != 'Rejected':
        flash('Only rejected bills can be deleted. Approved or pending bills cannot be deleted.', 'danger')
        return redirect(url_for('officer_dashboard'))

    g.db.execute('BEGIN IMMEDIATE')
    updated = g.db.execute("""
        UPDATE budget_bill_submissions
        SET is_deleted = 1, deleted_at = CURRENT_TIMESTAMP, deleted_by_officer_id = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND status = 'Rejected' AND COALESCE(is_deleted, 0) = 0
    """, (g.user['id'], bill_id)).rowcount
    if updated != 1:
        g.db.rollback()
        flash('Unable to delete this bill.', 'danger')
        return redirect(url_for('officer_dashboard'))
    g.db.execute("""
        INSERT INTO budget_bill_deleted_audit (
            bill_id, bill_number, panchayat_id, submitted_by_officer_id, deleted_by_officer_id,
            project_name, vendor_name, transaction_amount, previous_rejection_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        bill_id, bill['bill_number'], bill['panchayat_id'], bill['submitted_by_officer_id'],
        g.user['id'], bill['project_name'], bill['vendor_name'], bill['transaction_amount'],
        bill['verifier_remarks'] or bill['previous_rejection_reason'],
    ))
    g.db.commit()
    flash(f'Rejected bill {bill["bill_number"]} removed from active list. Verification audit history preserved.', 'info')
    return redirect(url_for('officer_dashboard'))


@app.route('/verification/bills')
@bill_readonly_required
def verify_bills_dashboard():
    status_filter = request.args.get('status', '').strip()
    conditions = []
    params = []
    if g.user['role'] == 'district_officer':
        assigned_district = g.db.execute(
            'SELECT name FROM districts WHERE id = ? AND active = 1',
            (g.user['district_officer_district_id'],),
        ).fetchone()
        if not assigned_district:
            return render_template('verification/bills.html', records=[], status_filter=status_filter, deleted_audit=[], can_verify=False)
        conditions.append('p.district = ?')
        params.append(assigned_district['name'])
    if status_filter == 'Deleted' and g.user['role'] == 'admin':
        conditions.append('COALESCE(b.is_deleted, 0) = 1')
    else:
        conditions.append('COALESCE(b.is_deleted, 0) = 0')
        if status_filter == 'Resubmitted':
            conditions.append("b.status = 'Submitted' AND COALESCE(b.resubmission_count, 0) > 0")
        elif status_filter in budget_bill_statuses:
            conditions.append('b.status = ?')
            params.append(status_filter)
    records = g.db.execute(f"""
        SELECT b.*, p.name AS panchayat_name, u.name AS submitter_name
        FROM budget_bill_submissions b
        JOIN panchayats p ON p.id = b.panchayat_id
        JOIN users u ON u.id = b.submitted_by_officer_id
        {'WHERE ' + ' AND '.join(conditions) if conditions else ''}
        ORDER BY CASE b.status WHEN 'Submitted' THEN 0 WHEN 'Under Review' THEN 1 WHEN 'Needs Correction' THEN 2 ELSE 3 END,
                 b.created_at DESC, b.id DESC
    """, params).fetchall()
    deleted_audit = g.db.execute("""
        SELECT d.*, p.name AS panchayat_name, u.name AS deleted_by_name
        FROM budget_bill_deleted_audit d
        JOIN panchayats p ON p.id = d.panchayat_id
        JOIN users u ON u.id = d.deleted_by_officer_id
        ORDER BY d.deleted_at DESC, d.id DESC
        LIMIT 20
    """).fetchall() if g.user['role'] == 'admin' else []
    return render_template(
        'verification/bills.html',
        records=records,
        status_filter=status_filter,
        deleted_audit=deleted_audit,
        can_verify=g.user['role'] == 'district_officer',
    )


@app.route('/verification/bills/<int:bill_id>')
@bill_readonly_required
def verify_bill_detail(bill_id):
    bill = _bill_for_user(bill_id, g.user)
    if not bill:
        abort(404)
    audit = g.db.execute("""
        SELECT a.*, u.name AS actor_name
        FROM budget_bill_verification_audit a JOIN users u ON u.id = a.actor_id
        WHERE a.bill_id = ? ORDER BY a.created_at ASC, a.id ASC
    """, (bill_id,)).fetchall()
    document_versions = g.db.execute("""
        SELECT v.*, u.name AS uploaded_by_name
        FROM budget_bill_document_versions v
        JOIN users u ON u.id = v.uploaded_by_officer_id
        WHERE v.bill_id = ?
        ORDER BY v.document_type ASC, v.version_number DESC
    """, (bill_id,)).fetchall()
    return render_template(
        'verification/bill_detail.html', bill=bill, audit=audit,
        document_versions=document_versions,
        can_verify=g.user['role'] == 'district_officer',
    )


@app.route('/verification/bills/<int:bill_id>/action', methods=['POST'])
@district_bill_verifier_required
def verify_bill_action(bill_id):
    bill = _bill_for_user(bill_id, g.user)
    if not bill:
        abort(404)
    action = request.form.get('action', '').strip()
    remarks = request.form.get('remarks', '').strip()
    verification_reference = request.form.get('verification_reference', '').strip()
    if action not in {'approve', 'reject', 'correction'}:
        flash('Select a valid verification action.', 'warning')
        return redirect(url_for('verify_bill_detail', bill_id=bill_id))
    if bill['submitted_by_officer_id'] == g.user['id']:
        flash('The submitting officer cannot approve, reject or correct their own bill.', 'danger')
        return redirect(url_for('verify_bill_detail', bill_id=bill_id))
    if bill['status'] in {'Verified', 'Rejected'}:
        flash('This bill has already reached a final status.', 'warning')
        return redirect(url_for('verify_bill_detail', bill_id=bill_id))
    if action in {'reject', 'correction'} and not remarks:
        flash('Remarks are required for rejection and correction requests.', 'warning')
        return redirect(url_for('verify_bill_detail', bill_id=bill_id))

    if action == 'approve':
        online_evidence = bill['bank_payment_proof_stored_filename'] or bill['payment_proof_stored_filename']
        cash_evidence = bill['cash_payment_voucher_stored_filename'] or bill['payment_proof_stored_filename']
        checklist_fields = (
            'original_receipt_reviewed', 'extracted_details_checked',
            'payment_evidence_reviewed', 'amount_beneficiary_confirmed',
            'final_approval_confirmation',
        )
        if any(request.form.get(field) != 'on' for field in checklist_fields):
            flash('Confirm the original receipt, extracted details, payment evidence, amount/beneficiary match and final approval before verifying.', 'warning')
            return redirect(url_for('verify_bill_detail', bill_id=bill_id))
        if not (bill['receipt_stored_filename'] or bill['original_bill_stored_filename']):
            flash('The original receipt is required before verification.', 'warning')
            return redirect(url_for('verify_bill_detail', bill_id=bill_id))
        if not online_evidence and not cash_evidence:
            flash('Payment proof is required before verification.', 'warning')
            return redirect(url_for('verify_bill_detail', bill_id=bill_id))
        if bill['payment_type'] in {'UPI', 'NEFT', 'RTGS'} and (not online_evidence or not verification_reference):
            flash('Enter the authorized bank record or statement reference before approving an online payment.', 'warning')
            return redirect(url_for('verify_bill_detail', bill_id=bill_id))
        if bill['payment_type'] == 'Cash' and (not cash_evidence or not verification_reference):
            flash('Enter the signed receipt and cashbook/voucher reference before approving a cash payment.', 'warning')
            return redirect(url_for('verify_bill_detail', bill_id=bill_id))
        verification_checklist = json.dumps({field: True for field in checklist_fields})
    else:
        verification_checklist = None

    target_status = {'approve': 'Verified', 'reject': 'Rejected', 'correction': 'Needs Correction'}[action]
    audit_action = {'approve': 'Approved', 'reject': 'Rejected', 'correction': 'Correction Requested'}[action]
    g.db.execute('BEGIN IMMEDIATE')
    current = g.db.execute(
        'SELECT status FROM budget_bill_submissions WHERE id = ?', (bill_id,)
    ).fetchone()
    if not current or current['status'] in {'Verified', 'Rejected'}:
        g.db.rollback()
        flash('This bill was already finalized by another verifier.', 'warning')
        return redirect(url_for('verify_bill_detail', bill_id=bill_id))
    if current['status'] != 'Under Review':
        g.db.execute("""
            UPDATE budget_bill_submissions
            SET status = 'Under Review', updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (bill_id,))
        _write_bill_audit(bill_id, 'Started Review', current['status'], 'Under Review', g.user['id'], remarks, g.user['id'])
        current_status = 'Under Review'
    else:
        current_status = current['status']
    g.db.execute("""
        UPDATE budget_bill_submissions
        SET status = ?, verifier_id = ?, verified_at = CURRENT_TIMESTAMP,
            verifier_remarks = ?, verification_reference = ?, verification_checklist = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND status = 'Under Review'
    """, (target_status, g.user['id'], remarks or None, verification_reference or None, verification_checklist, bill_id))
    _write_bill_audit(
        bill_id, audit_action, current_status, target_status, g.user['id'], remarks,
        g.user['id'], bill['ai_analysis_results'],
    )
    g.db.commit()
    submitter = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (bill['submitted_by_officer_id'],)).fetchone()
    resub_count = int(bill['resubmission_count'] or 0)
    if submitter:
        if target_status == 'Rejected':
            notification_service.send_notification(
                user_id=submitter['id'],
                title=f'Budget Bill Rejected: {bill["bill_number"]}',
                message=f'Rejected by the District Officer. Reason: {remarks[:140]}. Click to edit and resubmit the same bill.',
                link=url_for('officer_edit_rejected_bill', bill_id=bill_id),
                notification_type='rejected',
                recipient_role='officer',
                related_record_id=bill_id,
                related_record_type='budget_bill',
                event_key=f'budget-bill:{bill_id}:rejected:r{resub_count}:inapp:{submitter["id"]}',
            )
        elif target_status == 'Verified':
            notification_service.send_notification(
                user_id=submitter['id'],
                title=f'Budget Bill Approved: {bill["bill_number"]}',
                message=f'Your budget bill {bill["bill_number"]} has been verified and approved.',
                link=url_for('officer_bill_verification'),
                notification_type='success',
                recipient_role='officer',
                related_record_id=bill_id,
                related_record_type='budget_bill',
                event_key=f'budget-bill:{bill_id}:verified:r{resub_count}:inapp:{submitter["id"]}',
            )
        elif target_status == 'Needs Correction':
            notification_service.send_notification(
                user_id=submitter['id'],
                title=f'Bill Returned for Correction: {bill["bill_number"]}',
                message=f'District Officer requested corrections: {remarks[:140]}',
                link=url_for('officer_bill_verification'),
                notification_type='warning',
                recipient_role='officer',
                related_record_id=bill_id,
                related_record_type='budget_bill',
                event_key=f'budget-bill:{bill_id}:correction:r{resub_count}:inapp:{submitter["id"]}',
            )
    if target_status in {'Verified', 'Rejected'}:
        event_type = 'BUDGET_RECEIPT_APPROVED' if target_status == 'Verified' else 'BUDGET_RECEIPT_REJECTED'
        queue_email_notification(
            f'budget-bill:{bill_id}:decision:{target_status}:r{resub_count}', event_type, submitter,
            title=f'Budget receipt {target_status.lower()}: {bill["bill_number"]}',
            description=f'The receipt verification decision is {target_status.lower()}.',
            related_type='budget_transaction', related_id=bill_id, status=target_status,
            reason=remarks if target_status == 'Rejected' else None,
            link=url_for('officer_dashboard', _external=True) if target_status == 'Rejected' else url_for('officer_bill_verification', _external=True),
        )
    flash(f'Bill marked as {target_status}.', 'success')
    return redirect(url_for('verify_bill_detail', bill_id=bill_id))


@app.route('/verification/bills/<int:bill_id>/file/<string:file_kind>')
@bill_readonly_required
def verify_bill_file(bill_id, file_kind):
    bill = _bill_for_user(bill_id, g.user)
    fields = {
        'original': ('receipt_stored_filename', 'receipt_filename'),
        'receipt': ('receipt_stored_filename', 'receipt_filename'),
        'invoice': ('vendor_invoice_stored_filename', 'vendor_invoice_filename'),
        'bank': ('bank_payment_proof_stored_filename', 'bank_payment_proof_filename'),
        'cash': ('cash_payment_voucher_stored_filename', 'cash_payment_voucher_filename'),
        'payment': ('payment_proof_stored_filename', 'payment_proof_filename'),
        'work': ('work_completion_photo_stored_filename', 'work_completion_photo_filename'),
        'supporting_video': ('supporting_video_stored_filename', 'supporting_video_filename'),
    }
    if not bill or file_kind not in fields:
        abort(404)
    stored_field, original_field = fields[file_kind]
    stored_filename = bill[stored_field]
    if not stored_filename:
        abort(404)
    destination = os.path.join(app.config['UPLOAD_FOLDER'], stored_filename)
    if not os.path.isfile(destination):
        abort(404)
    return send_file(destination, as_attachment=False, download_name=bill[original_field] or stored_filename)


@app.route('/verification/bills/<int:bill_id>/document-version/<int:version_id>')
@bill_readonly_required
def verify_bill_document_version_file(bill_id, version_id):
    bill = _bill_for_user(bill_id, g.user)
    if not bill:
        abort(404)
    version = g.db.execute("""
        SELECT stored_filename, original_filename, content_type
        FROM budget_bill_document_versions
        WHERE id = ? AND bill_id = ?
    """, (version_id, bill_id)).fetchone()
    if not version:
        abort(404)
    destination = os.path.join(app.config['UPLOAD_FOLDER'], version['stored_filename'])
    if not os.path.isfile(destination):
        abort(404)
    download = request.args.get('download') == '1'
    response = send_file(
        destination,
        mimetype=version['content_type'],
        as_attachment=download,
        download_name=version['original_filename'] or version['stored_filename'],
    )
    response.headers['Cache-Control'] = 'no-store, private, max-age=0'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.route('/officer/duplicate-reports')
@role_required('officer')
def officer_duplicate_reports():
    panchayat_id = g.user['panchayat_id']
    status_filter = request.args.get('status', '').upper()
    valid_statuses = {'PENDING', 'APPROVED', 'REJECTED'}
    conditions = [
        'duplicate.panchayat_id = ?',
        'original.panchayat_id = duplicate.panchayat_id',
    ]
    params = [panchayat_id]
    if status_filter in valid_statuses:
        conditions.append('r.report_status = ?')
        params.append(status_filter)
    if status_filter not in valid_statuses:
        status_filter = ''

    reports = g.db.execute(f"""
        SELECT r.id, r.reason, r.report_status, r.created_at,
               duplicate.tracking_id AS duplicate_tracking_id,
               original.tracking_id AS original_tracking_id,
               duplicate.category, duplicate.subcategory,
               COALESCE(citizen.name, 'Citizen account unavailable') AS citizen_name
        FROM duplicate_reports r
        JOIN complaints duplicate ON duplicate.id = r.duplicate_complaint_id
        JOIN complaints original ON original.id = r.original_complaint_id
        LEFT JOIN users citizen ON citizen.id = r.citizen_id
        WHERE {' AND '.join(conditions)}
        ORDER BY CASE r.report_status WHEN 'PENDING' THEN 0 ELSE 1 END,
                 r.created_at DESC, r.id DESC
    """, params).fetchall()
    return render_template(
        'officer/duplicate_reports.html',
        reports=reports,
        status_filter=status_filter,
    )


@app.route('/officer/duplicate-reports/<int:report_id>')
@role_required('officer')
def officer_duplicate_report_detail(report_id):
    panchayat_id = g.user['panchayat_id']
    report = g.db.execute("""
        SELECT r.*
        FROM duplicate_reports r
        JOIN complaints duplicate ON duplicate.id = r.duplicate_complaint_id
        JOIN complaints original ON original.id = r.original_complaint_id
        WHERE r.id = ?
          AND duplicate.panchayat_id = ?
          AND original.panchayat_id = duplicate.panchayat_id
    """, (report_id, panchayat_id)).fetchone()
    if not report:
        abort(404)

    duplicate_complaint = g.db.execute("""
        SELECT c.*, p.name AS panchayat_name,
               COALESCE(citizen.name, 'Citizen account unavailable') AS citizen_name,
               citizen.email AS citizen_email, citizen.phone AS citizen_phone
        FROM complaints c
        JOIN panchayats p ON p.id = c.panchayat_id
        LEFT JOIN users citizen ON citizen.id = c.citizen_id
        WHERE c.id = ? AND c.panchayat_id = ?
    """, (report['duplicate_complaint_id'], panchayat_id)).fetchone()
    original_complaint = g.db.execute("""
        SELECT c.*, p.name AS panchayat_name,
               COALESCE(citizen.name, 'Citizen account unavailable') AS citizen_name,
               citizen.email AS citizen_email, citizen.phone AS citizen_phone
        FROM complaints c
        JOIN panchayats p ON p.id = c.panchayat_id
        LEFT JOIN users citizen ON citizen.id = c.citizen_id
        WHERE c.id = ? AND c.panchayat_id = ?
    """, (report['original_complaint_id'], panchayat_id)).fetchone()
    attachments = {}
    for complaint in (duplicate_complaint, original_complaint):
        attachments[complaint['id']] = g.db.execute("""
            SELECT id, content_type, file_size
            FROM complaint_attachments
            WHERE complaint_id = ?
            ORDER BY id
        """, (complaint['id'],)).fetchall()
    decision_email = g.db.execute("""
        SELECT delivery_status, error_message, sent_at
        FROM duplicate_report_email_notifications
        WHERE report_id = ?
        ORDER BY created_at DESC, id DESC
        LIMIT 1
    """, (report_id,)).fetchone()
    return render_template(
        'officer/duplicate_report_detail.html',
        report=report,
        duplicate_complaint=duplicate_complaint,
        original_complaint=original_complaint,
        attachments=attachments,
        decision_email=decision_email,
    )


@app.route('/officer/duplicate-reports/<int:report_id>/decision', methods=['POST'])
@role_required('officer')
def officer_decide_duplicate_report(report_id):
    decision = request.form.get('decision', '').upper()
    officer_remark = request.form.get('officer_remark', '').strip()
    if decision not in {'APPROVED', 'REJECTED'}:
        abort(400, description='Select a valid duplicate report decision.')
    if not officer_remark or len(officer_remark) > 2000:
        flash('Provide officer remarks of up to 2,000 characters before deciding.', 'warning')
        return redirect(url_for('officer_duplicate_report_detail', report_id=report_id))

    g.db.execute('BEGIN IMMEDIATE')
    report = g.db.execute("""
        SELECT r.*, duplicate.tracking_id AS duplicate_tracking_id,
               duplicate.status AS duplicate_status,
               duplicate.duplicate_of_complaint_id,
               duplicate.panchayat_id AS duplicate_panchayat_id,
               original.tracking_id AS original_tracking_id,
               original.status AS original_status,
               original.duplicate_of_complaint_id AS original_duplicate_of_complaint_id,
               citizen.email AS citizen_email
        FROM duplicate_reports r
        JOIN complaints duplicate ON duplicate.id = r.duplicate_complaint_id
        JOIN complaints original ON original.id = r.original_complaint_id
        LEFT JOIN users citizen ON citizen.id = r.citizen_id
        WHERE r.id = ?
          AND duplicate.panchayat_id = ?
          AND original.panchayat_id = duplicate.panchayat_id
    """, (report_id, g.user['panchayat_id'])).fetchone()
    if not report:
        g.db.rollback()
        abort(404)
    if report['report_status'] != 'PENDING':
        g.db.rollback()
        flash('This duplicate report has already been reviewed.', 'warning')
        return redirect(url_for('officer_duplicate_report_detail', report_id=report_id))
    if (
        report['duplicate_status'] == 'DUPLICATE'
        or report['duplicate_of_complaint_id'] is not None
    ):
        g.db.rollback()
        flash('This complaint has already been marked as a duplicate.', 'warning')
        return redirect(url_for('officer_duplicate_report_detail', report_id=report_id))
    if decision == 'APPROVED' and (
        report['original_status'] == 'DUPLICATE'
        or report['original_duplicate_of_complaint_id'] is not None
        or report['duplicate_complaint_id'] == report['original_complaint_id']
    ):
        g.db.rollback()
        flash('The original complaint is no longer eligible for a duplicate relationship.', 'warning')
        return redirect(url_for('officer_duplicate_report_detail', report_id=report_id))

    if decision == 'APPROVED':
        changed = g.db.execute("""
            UPDATE complaints
            SET status = 'DUPLICATE',
                duplicate_of_complaint_id = ?,
                duplicate_reviewed_by = ?,
                duplicate_reviewed_at = CURRENT_TIMESTAMP,
                duplicate_reason = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND panchayat_id = ?
              AND status != 'DUPLICATE'
              AND duplicate_of_complaint_id IS NULL
        """, (
            report['original_complaint_id'], g.user['id'], officer_remark,
            report['duplicate_complaint_id'], g.user['panchayat_id'],
        )).rowcount
        if changed != 1:
            g.db.rollback()
            flash('The duplicate complaint changed while this report was being reviewed.', 'warning')
            return redirect(url_for('officer_duplicate_report_detail', report_id=report_id))
        new_status = 'DUPLICATE'
    else:
        new_status = report['duplicate_status']

    updated = g.db.execute("""
        UPDATE duplicate_reports
        SET report_status = ?, reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP,
            officer_remark = ?
        WHERE id = ? AND report_status = 'PENDING'
    """, (decision, g.user['id'], officer_remark, report_id)).rowcount
    if updated != 1:
        g.db.rollback()
        flash('This duplicate report has already been reviewed.', 'warning')
        return redirect(url_for('officer_duplicate_report_detail', report_id=report_id))

    g.db.execute("""
        INSERT INTO complaint_logs (
            complaint_id, action_by_user_id, old_status, new_status, notes
        ) VALUES (?, ?, ?, ?, ?)
    """, (
        report['duplicate_complaint_id'], g.user['id'], report['duplicate_status'],
        new_status,
        (
            f"Marked duplicate of {report['original_tracking_id']}. Officer remarks: {officer_remark}"
            if decision == 'APPROVED'
            else f"Duplicate report rejected. Officer remarks: {officer_remark}"
        ),
    ))

    subject, _, _ = email_service.duplicate_decision_email_content(
        decision,
        report['duplicate_tracking_id'],
        report['original_tracking_id'],
        officer_remark,
    )
    email_cursor = g.db.execute("""
        INSERT INTO duplicate_report_email_notifications (
            report_id, notification_type, recipient_email, subject, delivery_status
        ) VALUES (?, ?, ?, ?, 'PENDING')
    """, (report_id, decision, report['citizen_email'], subject))
    email_notification_id = email_cursor.lastrowid
    g.db.commit()

    email_status = send_duplicate_report_decision_email(email_notification_id)
    if decision == 'APPROVED':
        message = 'Complaint marked as duplicate; its history and evidence remain preserved.'
    else:
        message = 'Duplicate report rejected; the complaint remains active.'
    if email_status == 'SENT':
        flash(f'{message} The decision email was accepted by SMTP.', 'success')
    elif email_status == 'PENDING':
        flash(f'{message} The decision email is pending configuration or processing.', 'info')
    else:
        flash(f'{message} The decision was saved, but the citizen email could not be submitted.', 'warning')
    return redirect(url_for('officer_duplicate_report_detail', report_id=report_id))


@app.route('/officer/complaints')
@role_required('officer')
def officer_complaints():
    panchayat_id = g.user['panchayat_id']
    cursor = g.db.cursor()

    status_filter = request.args.get('status', '')
    category_filter = request.args.get('category', '')
    urgency_filter = request.args.get('urgency', '')
    search_query = request.args.get('q', '').strip()

    query = """
        SELECT c.*, u.name as citizen_name, u.phone as citizen_phone
        FROM complaints c
        JOIN users u ON c.citizen_id = u.id
        WHERE c.panchayat_id = ? AND c.status != 'DUPLICATE'
    """
    params = [panchayat_id]

    if status_filter:
        query += " AND c.status = ?"
        params.append(status_filter)
    if category_filter:
        query += " AND c.category = ?"
        params.append(category_filter)
    if urgency_filter:
        query += " AND c.urgency = ?"
        params.append(urgency_filter)
    if search_query:
        query += " AND (c.title LIKE ? OR c.tracking_id LIKE ? OR c.description LIKE ?)"
        wildcard = f"%{search_query}%"
        params.extend([wildcard, wildcard, wildcard])

    query += " ORDER BY CASE c.urgency WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 WHEN 'Medium' THEN 3 ELSE 4 END, c.created_at DESC"

    cursor.execute(query, params)
    complaints = cursor.fetchall()

    return render_template(
        'officer/complaints.html',
        complaints=complaints,
        status_filter=status_filter,
        category_filter=category_filter,
        urgency_filter=urgency_filter,
        search_query=search_query
    )

@app.route('/officer/complaint/<int:complaint_id>', methods=['GET', 'POST'])
@role_required('officer')
def officer_complaint_detail(complaint_id):
    panchayat_id = g.user['panchayat_id']
    cursor = g.db.cursor()

    cursor.execute("""
        SELECT c.*, p.name as panchayat_name, u.name as citizen_name,
               u.phone as citizen_phone, u.email as citizen_email,
               original.id AS duplicate_original_id,
               original.tracking_id AS duplicate_original_tracking_id,
               en.delivery_status AS email_delivery_status,
               en.error_message AS email_error_message, en.sent_at AS email_sent_at
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        JOIN users u ON c.citizen_id = u.id
        LEFT JOIN complaints original ON original.id = c.duplicate_of_complaint_id
        LEFT JOIN complaint_email_notifications en
          ON en.complaint_id = c.id AND en.notification_type = ?
        WHERE c.id = ? AND c.panchayat_id = ?
    """, (email_service.COMPLAINT_REGISTERED, complaint_id, panchayat_id))
    complaint = cursor.fetchone()

    if not complaint:
        flash("Grievance record not found or not in your jurisdiction.", "danger")
        return redirect(url_for('officer_complaints'))

    if request.method == 'POST':
        if complaint['status'] == 'DUPLICATE':
            flash('Duplicate decisions must be managed through Duplicate Complaint Reports.', 'warning')
            return redirect(url_for('officer_complaints'))
        new_status = request.form.get('status', complaint['status'])
        officer_notes = request.form.get('officer_action_notes', '').strip()
        resolution_notes = request.form.get('resolution_notes', '').strip()
        urgency = request.form.get('urgency', complaint['urgency'])
        if new_status not in {'Pending', 'Assigned', 'In Progress', 'Resolved', 'Rejected'}:
            abort(400, description='Select a valid complaint status.')
        if urgency not in {'Low', 'Medium', 'High', 'Critical'}:
            abort(400, description='Select a valid urgency.')

        if new_status == 'Rejected' and not officer_notes:
            flash('Provide a documented reason when rejecting a complaint.', 'warning')
            return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))

        before_photo = after_photo = before_video = after_video = None
        if new_status == 'Resolved':
            repair_description = request.form.get('repair_description', '').strip() or resolution_notes
            work_details = request.form.get('work_details', '').strip()
            completion_date = request.form.get('completion_date', '').strip()
            if not repair_description or not completion_date:
                flash('Repair description and completion date are required before submitting repair verification.', 'warning')
                return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))
            try:
                date.fromisoformat(completion_date)
            except ValueError:
                flash('Enter a valid repair completion date.', 'warning')
                return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))
            try:
                materials = parse_repair_materials(request.form)
            except ValueError as error:
                flash(str(error), 'warning')
                return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))
            if not materials:
                flash('Record at least one material used for repair (new, available stock, or reused/recovered).', 'warning')
                return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))
            try:
                before_photo = save_accountability_photo(request.files.get('before_photo'), 'repair_before')
                before_video = save_accountability_video(request.files.get('before_video'), 'repair_before_vid')
                after_photo = save_accountability_photo(request.files.get('after_photo'), 'repair_after')
                after_video = save_accountability_video(request.files.get('after_video'), 'repair_after_vid')
            except ValueError as error:
                cleanup_accountability_files(before_photo, before_video, after_photo, after_video)
                flash(str(error), 'warning')
                return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))
            if not before_photo or not before_video:
                cleanup_accountability_files(before_photo, before_video, after_photo, after_video)
                flash('Mandatory before-repair photo and video are required before submitting completion.', 'warning')
                return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))
            if not after_photo or not after_video:
                cleanup_accountability_files(before_photo, before_video, after_photo, after_video)
                flash('Mandatory after-repair photo and video are required before submitting completion.', 'warning')
                return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))
            total_estimated_cost = round(sum(m['estimated_cost'] for m in materials), 2)
            cursor.execute("""
                INSERT INTO repair_evidence (
                    complaint_id, officer_id, before_photo_filename, before_photo_content_type,
                    after_photo_filename, after_photo_content_type,
                    before_video_filename, before_video_content_type,
                    after_video_filename, after_video_content_type,
                    repair_description, work_details, completion_date, total_estimated_cost
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                complaint_id, g.user['id'],
                before_photo['filename'], before_photo['content_type'],
                after_photo['filename'], after_photo['content_type'],
                before_video['filename'], before_video['content_type'],
                after_video['filename'], after_video['content_type'],
                repair_description, work_details or None, completion_date, total_estimated_cost,
            ))
            repair_evidence_id = cursor.lastrowid
            cursor.executemany("""
                INSERT INTO repair_materials (
                    repair_evidence_id, complaint_id, material_name, quantity,
                    source, is_reused, estimated_cost, suitability_notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (
                    repair_evidence_id, complaint_id, m['material_name'], m['quantity'],
                    m['source'], m['is_reused'], m['estimated_cost'], m['suitability_notes'],
                )
                for m in materials
            ])

        # Resolution photo upload
        resolution_photo = complaint['resolution_photo_url']
        if 'resolution_photo' in request.files:
            file = request.files['resolution_photo']
            if file and file.filename != '' and allowed_file(file.filename):
                filename = secure_filename(f"res_{int(datetime.now().timestamp())}_{file.filename}")
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
                resolution_photo = filename

        old_status = complaint['status']
        cursor.execute("""
            UPDATE complaints
            SET status = ?, urgency = ?, officer_action_notes = ?, resolution_notes = ?,
                resolution_photo_url = ?, assigned_officer_id = ?,
                workflow_status = CASE WHEN ? = 'Resolved' THEN 'Awaiting Citizen Verification' ELSE ? END,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (new_status, urgency, officer_notes, resolution_notes, resolution_photo, g.user['id'], new_status, new_status, complaint_id))

        # Log action
        cursor.execute("""
            INSERT INTO complaint_logs (complaint_id, action_by_user_id, old_status, new_status, notes)
            VALUES (?, ?, ?, ?, ?)
        """, (complaint_id, g.user['id'], old_status, new_status, officer_notes or resolution_notes or f"Status updated to {new_status}"))
        write_complaint_history(complaint_id, g.user['id'], 'Officer Status Update', accountability_status(complaint), 'Awaiting Citizen Verification' if new_status == 'Resolved' else new_status, officer_notes or resolution_notes)

        g.db.commit()

        # Notify citizen
        notification_service.notify_status_update(complaint, new_status, officer_notes or resolution_notes)
        if old_status != new_status:
            event_type = (
                'COMPLAINT_REJECTED' if new_status == 'Rejected'
                else 'REPAIR_COMPLETED' if new_status == 'Resolved'
                else 'COMPLAINT_ACCEPTED' if new_status == 'In Progress' and old_status in {'Pending', 'Assigned', 'Reopened'}
                else 'COMPLAINT_STATUS_UPDATED'
            )
            citizen_recipient = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (complaint['citizen_id'],)).fetchone()
            queue_email_notification(
                f'complaint:{complaint_id}:status:{old_status}:{new_status}:{uuid.uuid4().hex[:8]}', event_type,
                citizen_recipient, title=f'Complaint {complaint["tracking_id"]}: {"Accepted - In Progress" if event_type == "COMPLAINT_ACCEPTED" else new_status}',
                description=(officer_notes or resolution_notes or f'Your complaint status changed from {old_status} to {new_status}.'),
                related_type='complaint', related_id=complaint_id, status='Awaiting Citizen Verification' if new_status == 'Resolved' else new_status,
                reason=officer_notes if new_status == 'Rejected' else None,
                link=url_for('view_complaint', complaint_id=complaint_id, _external=True),
            )
        if new_status == 'Resolved':
            citizen = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (complaint['citizen_id'],)).fetchone()
            queue_email_notification(
                f'complaint:{complaint_id}:verify:{uuid.uuid4().hex[:8]}',
                'CITIZEN_VERIFICATION_REQUESTED', citizen,
                title=f'Please verify repair: {complaint["tracking_id"]}',
                description='Repair evidence and material records were submitted. Please review the work and confirm whether the problem is resolved.',
                related_type='complaint', related_id=complaint_id, status='Awaiting Citizen Verification',
                link=url_for('view_complaint', complaint_id=complaint_id, _external=True),
            )

        flash(f"Complaint {complaint['tracking_id']} updated successfully!", "success")
        return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))

    # Audit logs
    cursor.execute("""
        SELECT cl.*, u.name as action_by_name, u.role as action_by_role
        FROM complaint_logs cl
        JOIN users u ON cl.action_by_user_id = u.id
        WHERE cl.complaint_id = ?
        ORDER BY cl.created_at ASC
    """, (complaint_id,))
    logs = cursor.fetchall()

    cursor.execute("""
        SELECT id, content_type, file_size
        FROM complaint_attachments
        WHERE complaint_id = ?
        ORDER BY id ASC
    """, (complaint_id,))
    offline_attachments = cursor.fetchall()
    evidence_items = cursor.execute("""
        SELECT id, evidence_type, original_filename, content_type, file_size, created_at
        FROM complaint_evidence
        WHERE complaint_id = ?
        ORDER BY id ASC
    """, (complaint_id,)).fetchall()

    image_analysis = cursor.execute("""
        SELECT * FROM complaint_image_analyses
        WHERE complaint_id = ?
    """, (complaint_id,)).fetchone()

    repair_evidence = cursor.execute("""
        SELECT r.*, u.name AS officer_name
        FROM repair_evidence r JOIN users u ON u.id = r.officer_id
        WHERE r.complaint_id = ?
        ORDER BY r.created_at DESC, r.id DESC
    """, (complaint_id,)).fetchall()
    repair_materials_by_evidence = load_repair_materials_map(complaint_id)
    escalations = cursor.execute("""
        SELECT e.*, citizen.name AS citizen_name, d.name AS district_officer_name
        FROM complaint_escalations e
        JOIN users citizen ON citizen.id = e.citizen_id
        LEFT JOIN users d ON d.id = e.district_officer_id
        WHERE e.complaint_id = ?
        ORDER BY e.created_at DESC, e.id DESC
    """, (complaint_id,)).fetchall()
    explanations = cursor.execute("""
        SELECT x.*, u.name AS officer_name
        FROM officer_explanations x
        JOIN users u ON u.id = x.officer_id
        JOIN complaint_escalations e ON e.id = x.escalation_id
        WHERE e.complaint_id = ?
        ORDER BY x.created_at DESC, x.id DESC
    """, (complaint_id,)).fetchall()
    district_audit = cursor.execute("""
        SELECT a.*, u.name AS district_officer_name
        FROM district_action_audit a
        JOIN users u ON u.id = a.district_officer_id
        WHERE a.complaint_id = ?
        ORDER BY a.created_at DESC, a.id DESC
    """, (complaint_id,)).fetchall()

    return render_template(
        'officer/complaint_detail.html',
        complaint=complaint,
        logs=logs,
        offline_attachments=offline_attachments,
        evidence_items=evidence_items,
        image_analysis=image_analysis,
        repair_evidence=repair_evidence,
        repair_materials_by_evidence=repair_materials_by_evidence,
        material_sources=REPAIR_MATERIAL_SOURCES,
        escalations=escalations,
        explanations=explanations,
        district_audit=district_audit,
    )

@app.route('/officer/complaint/<int:complaint_id>/image-analysis/retry', methods=['POST'])
@role_required('officer')
def retry_officer_complaint_image_analysis(complaint_id):
    complaint = g.db.execute("""
        SELECT id, tracking_id, panchayat_id, title, description, category, photo_url
        FROM complaints
        WHERE id = ? AND panchayat_id = ?
    """, (complaint_id, g.user['panchayat_id'])).fetchone()
    if not complaint:
        flash('Complaint not found in your Gram Panchayat.', 'danger')
        return redirect(url_for('officer_complaints'))

    photo_filename = complaint['photo_url']
    if (
        not photo_filename
        or os.path.basename(photo_filename) != photo_filename
        or os.path.splitext(photo_filename)[1].lower() not in {'.jpg', '.jpeg', '.png', '.webp'}
    ):
        flash('This complaint has no valid photograph to analyze.', 'warning')
        return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))

    persist_complaint_image_analysis(
        g.db.cursor(),
        complaint['id'],
        complaint['tracking_id'],
        photo_filename,
        complaint['title'],
        complaint['description'],
        complaint['category'],
    )
    analysis = g.db.execute("""
        SELECT status FROM complaint_image_analyses WHERE complaint_id = ?
    """, (complaint_id,)).fetchone()
    if analysis and analysis['status'] == 'completed':
        flash(f"AI image analysis completed for {complaint['tracking_id']}.", 'success')
    elif analysis and analysis['status'] == 'pending':
        flash('AI image analysis is already in progress. Refresh the complaint shortly.', 'info')
    else:
        flash(
            'Gemini analysis is still unavailable. The complaint and photograph are preserved; try again later.',
            'warning'
        )
    return redirect(url_for('officer_complaint_detail', complaint_id=complaint_id))

@app.route('/officer/map')
@role_required('officer')
def officer_map():
    panchayat_id = g.user['panchayat_id']
    cursor = g.db.cursor()

    cursor.execute("""
        SELECT c.*, p.name as panchayat_name, u.name as citizen_name
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        JOIN users u ON c.citizen_id = u.id
        WHERE c.panchayat_id = ? AND c.status != 'DUPLICATE'
          AND c.latitude IS NOT NULL AND c.longitude IS NOT NULL
    """, (panchayat_id,))
    complaints = cursor.fetchall()

    cursor.execute("SELECT * FROM panchayats WHERE id = ?", (panchayat_id,))
    panchayat = cursor.fetchone()

    return render_template('officer/map.html', complaints=complaints, panchayat=panchayat)

@app.route('/officer/ai-suggestions')
@role_required('officer')
def officer_ai_suggestions():
    panchayat_id = g.user['panchayat_id']
    cursor = g.db.cursor()

    cursor.execute("""
        SELECT * FROM ai_development_suggestions
        WHERE panchayat_id = ?
        ORDER BY priority_score DESC, created_at DESC
    """, (panchayat_id,))
    suggestions = cursor.fetchall()

    return render_template('officer/ai_suggestions.html', suggestions=suggestions)

@app.route('/officer/ai-suggestions/generate', methods=['POST'])
@role_required('officer')
def officer_generate_ai_suggestions():
    panchayat_id = g.user['panchayat_id']
    new_suggestions = generate_ai_development_suggestions_for_panchayat(g.db, panchayat_id)

    cursor = g.db.cursor()
    for s in new_suggestions:
        # Check if already exists with same title
        cursor.execute("SELECT id FROM ai_development_suggestions WHERE panchayat_id = ? AND suggestion_title = ?", (panchayat_id, s['suggestion_title']))
        if not cursor.fetchone():
            cursor.execute("""
                INSERT INTO ai_development_suggestions (panchayat_id, suggestion_title, sector, rationale, suggested_action, estimated_budget, priority_score, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'Pending')
            """, (panchayat_id, s['suggestion_title'], s['sector'], s['rationale'], s['suggested_action'], s['estimated_budget'], s['priority_score']))
    g.db.commit()

    flash(f"AI pattern analysis complete! Generated {len(new_suggestions)} development recommendations.", "success")
    return redirect(url_for('officer_ai_suggestions'))

@app.route('/officer/ai-suggestions/<int:suggestion_id>/convert', methods=['POST'])
@role_required('officer')
def convert_suggestion_to_project(suggestion_id):
    panchayat_id = g.user['panchayat_id']
    cursor = g.db.cursor()
    cursor.execute("SELECT * FROM ai_development_suggestions WHERE id = ? AND panchayat_id = ?", (suggestion_id, panchayat_id))
    sug = cursor.fetchone()

    if not sug:
        flash("Suggestion not found.", "danger")
        return redirect(url_for('officer_ai_suggestions'))

    # Insert into development_projects
    cursor.execute("""
        INSERT INTO development_projects (
            panchayat_id, project_name, category, description,
            sanctioned_amount, expenditure_amount, start_date, progress_percent, status
        ) VALUES (?, ?, ?, ?, ?, 0.0, ?, 0, 'Proposed')
    """, (
        panchayat_id, sug['suggestion_title'], sug['sector'], sug['suggested_action'],
        sug['estimated_budget'], str(date.today())
    ))

    # Mark suggestion as Converted
    cursor.execute("UPDATE ai_development_suggestions SET status = 'Converted to Project' WHERE id = ?", (suggestion_id,))
    g.db.commit()

    flash(f"Successfully converted AI suggestion into a Proposed Development Project!", "success")
    return redirect(url_for('officer_inspections'))

@app.route('/officer/inspections', methods=['GET', 'POST'])
@role_required('officer')
def officer_inspections():
    panchayat_id = g.user['panchayat_id']
    cursor = g.db.cursor()

    if request.method == 'POST':
        project_id = request.form.get('project_id', type=int)
        stage = request.form.get('stage', '').strip()
        quality_score = request.form.get('quality_score', type=int)
        remarks = request.form.get('remarks', '').strip()
        action_required = request.form.get('action_required', '').strip()
        progress_update = request.form.get('progress_percent', type=int)
        inspection_date = request.form.get('inspection_date') or str(date.today())

        cursor.execute("SELECT id FROM development_projects WHERE id = ? AND panchayat_id = ?", (project_id, panchayat_id))
        if not cursor.fetchone():
            flash("Unauthorized: Selected project does not belong to your Gram Panchayat.", "danger")
            return redirect(url_for('officer_inspections'))

        photo_filename = None
        if 'photo' in request.files:
            file = request.files['photo']
            if file and file.filename != '' and allowed_file(file.filename):
                filename = secure_filename(f"insp_{int(datetime.now().timestamp())}_{file.filename}")
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
                photo_filename = filename

        cursor.execute("""
            INSERT INTO inspections (
                project_id, officer_id, inspection_date, stage, quality_score,
                remarks, photo_url, action_required, is_approved
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        """, (project_id, g.user['id'], inspection_date, stage, quality_score, remarks, photo_filename, action_required))

        if progress_update is not None and 0 <= progress_update <= 100:
            status_val = 'Completed' if progress_update == 100 else 'Ongoing'
            cursor.execute("UPDATE development_projects SET progress_percent = ?, status = ? WHERE id = ?", (progress_update, status_val, project_id))

        g.db.commit()
        flash("Quality inspection recorded successfully!", "success")
        return redirect(url_for('officer_inspections'))

    # List projects in this panchayat
    cursor.execute("SELECT * FROM development_projects WHERE panchayat_id = ? ORDER BY id DESC", (panchayat_id,))
    projects = cursor.fetchall()

    # List past inspections
    cursor.execute("""
        SELECT i.*, dp.project_name, dp.category, u.name as officer_name
        FROM inspections i
        JOIN development_projects dp ON i.project_id = dp.id
        JOIN users u ON i.officer_id = u.id
        WHERE dp.panchayat_id = ?
        ORDER BY i.inspection_date DESC
    """, (panchayat_id,))
    inspections = cursor.fetchall()

    # Citizen feedback on projects
    cursor.execute("""
        SELECT f.*, dp.project_name, u.name as citizen_name
        FROM citizen_inspections_feedback f
        JOIN development_projects dp ON f.project_id = dp.id
        JOIN users u ON f.citizen_id = u.id
        WHERE dp.panchayat_id = ?
        ORDER BY f.created_at DESC
    """, (panchayat_id,))
    citizen_feedbacks = cursor.fetchall()

    return render_template('officer/inspections.html', projects=projects, inspections=inspections, citizen_feedbacks=citizen_feedbacks)



def render_officer_budget_management(editing_record=None, form_data=None):
    panchayat_id = g.user['panchayat_id']
    panchayat = g.db.execute(
        "SELECT * FROM panchayats WHERE id = ?", (panchayat_id,)
    ).fetchone()
    search_q = request.args.get('q', '').strip()
    category_filter = request.args.get('category', '').strip()
    status_filter = request.args.get('status', '').strip()
    page = max(request.args.get('page', type=int) or 1, 1)
    per_page = 10

    where = "WHERE br.panchayat_id = ?"
    params = [panchayat_id]
    if search_q:
        where += " AND (br.project_name LIKE ? OR br.description LIKE ?)"
        params.extend((f"%{search_q}%", f"%{search_q}%"))
    if category_filter in BUDGET_CATEGORIES:
        where += " AND br.category = ?"
        params.append(category_filter)
    if status_filter == 'published':
        where += " AND br.is_published = 1"
    elif status_filter == 'unpublished':
        where += " AND br.is_published = 0"

    total_count = g.db.execute(
        f"SELECT COUNT(*) FROM budget_records br {where}", params
    ).fetchone()[0]
    total_pages = max((total_count + per_page - 1) // per_page, 1)
    page = min(page, total_pages)
    records = g.db.execute(
        f"""
        SELECT br.*, u.name AS officer_name
        FROM budget_records br
        JOIN users u ON u.id = br.created_by_officer_id
        {where}
        ORDER BY br.updated_at DESC, br.id DESC
        LIMIT ? OFFSET ?
        """,
        params + [per_page, (page - 1) * per_page],
    ).fetchall()

    return render_template(
        'officer/budget_management.html',
        panchayat=panchayat,
        records=records,
        editing_record=editing_record,
        form_data=form_data or {},
        category_options=BUDGET_CATEGORIES,
        search_q=search_q,
        category_filter=category_filter,
        status_filter=status_filter,
        page=page,
        total_pages=total_pages,
    )


@app.route('/officer/budget-management', methods=['GET', 'POST'])
@role_required('officer')
def officer_budget_management():
    if not g.user['panchayat_id']:
        flash('Your officer account is not assigned to a Gram Panchayat.', 'danger')
        return redirect(url_for('officer_dashboard'))

    if request.method == 'POST':
        saved_documents = []
        try:
            values = budget_form_values()
            uploads = request.files.getlist('documents')
            if len(uploads) > 10:
                raise ValueError('Upload no more than 10 supporting documents.')
            for upload in uploads:
                saved = save_officer_upload(
                    upload,
                    'budget_document',
                    {'.pdf', '.jpg', '.jpeg', '.png', '.webp'},
                )
                if saved:
                    saved_documents.append(saved)
        except (ValueError, OSError) as error:
            for saved in saved_documents:
                cleanup_officer_upload(saved['stored_filename'])
            flash(str(error), 'warning')
            return render_officer_budget_management(form_data=request.form)

        try:
            g.db.execute('BEGIN IMMEDIATE')
            cursor = g.db.execute("""
                INSERT INTO budget_records (
                    panchayat_id, created_by_officer_id, financial_year,
                    project_name, description, category, allocated_amount,
                    expenditure_amount, remaining_balance, is_published
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                g.user['panchayat_id'], g.user['id'], values['financial_year'],
                values['project_name'], values['description'], values['category'],
                values['allocated_amount'], values['expenditure_amount'],
                values['remaining_balance'],
                1 if request.form.get('publish_now') == '1' else 0,
            ))
            record_id = cursor.lastrowid
            for saved in saved_documents:
                g.db.execute("""
                    INSERT INTO budget_documents (
                        budget_record_id, original_filename, stored_filename,
                        content_type, file_size
                    ) VALUES (?, ?, ?, ?, ?)
                """, (
                    record_id, saved['original_filename'], saved['stored_filename'],
                    saved['content_type'], saved['file_size'],
                ))
            g.db.commit()
        except sqlite3.Error:
            g.db.rollback()
            for saved in saved_documents:
                cleanup_officer_upload(saved['stored_filename'])
            app.logger.exception("Could not save officer budget record.")
            flash('The budget record could not be saved. Please try again.', 'danger')
            return render_officer_budget_management(form_data=request.form)

        budget_record = g.db.execute('SELECT project_name, is_published FROM budget_records WHERE id = ?', (record_id,)).fetchone()
        for officer_recipient in notification_service.panchayat_officer_recipients(g.db, g.user['panchayat_id']):
            queue_email_notification(
                f'budget:{record_id}:created:officer:{officer_recipient["id"]}', 'BUDGET_CREATED',
                officer_recipient, title=f'Budget transaction created: {budget_record["project_name"]}',
                description='A budget transaction was recorded for your Gram Panchayat.',
                related_type='budget', related_id=record_id,
                status='Published' if budget_record['is_published'] else 'Draft',
                link=url_for('officer_budget_management', _external=True),
            )
        notify_administrators(
            f'budget:{record_id}:created', 'BUDGET_CREATED',
            title=f'New budget transaction: {budget_record["project_name"]}',
            description='A Gram Panchayat budget transaction was created.',
            related_type='budget', related_id=record_id, status='Published' if budget_record['is_published'] else 'Draft',
            link=url_for('admin_budget_records', _external=True),
        )
        if budget_record['is_published']:
            notify_panchayat_citizens(
                f'budget:{record_id}:published', 'BUDGET_PUBLISHED', g.user['panchayat_id'],
                title=f'New public budget information: {budget_record["project_name"]}',
                description='A new budget transaction has been published for your Gram Panchayat.',
                related_type='budget', related_id=record_id, preference='budget_updates',
                link=url_for('public_budget', _external=True),
            )
        flash('Budget record saved successfully.', 'success')
        return redirect(url_for('officer_budget_management'))

    return render_officer_budget_management()


@app.route('/officer/budget-record/<int:record_id>/edit', methods=['GET', 'POST'])
@role_required('officer')
def edit_officer_budget_record(record_id):
    record = g.db.execute("""
        SELECT * FROM budget_records
        WHERE id = ? AND panchayat_id = ?
    """, (record_id, g.user['panchayat_id'])).fetchone()
    if not record:
        abort(404)

    if request.method == 'POST':
        saved_documents = []
        try:
            values = budget_form_values()
            uploads = request.files.getlist('documents')
            if len(uploads) > 10:
                raise ValueError('Upload no more than 10 supporting documents.')
            for upload in uploads:
                saved = save_officer_upload(
                    upload,
                    'budget_document',
                    {'.pdf', '.jpg', '.jpeg', '.png', '.webp'},
                )
                if saved:
                    saved_documents.append(saved)
        except (ValueError, OSError) as error:
            for saved in saved_documents:
                cleanup_officer_upload(saved['stored_filename'])
            flash(str(error), 'warning')
            return render_officer_budget_management(record, request.form)

        try:
            g.db.execute('BEGIN IMMEDIATE')
            published = 1 if request.form.get('publish_now') == '1' else record['is_published']
            g.db.execute("""
                UPDATE budget_records
                SET financial_year = ?, project_name = ?, description = ?,
                    category = ?, allocated_amount = ?, expenditure_amount = ?,
                    remaining_balance = ?, is_published = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND panchayat_id = ?
            """, (
                values['financial_year'], values['project_name'],
                values['description'], values['category'],
                values['allocated_amount'], values['expenditure_amount'],
                values['remaining_balance'], published,
                record_id, g.user['panchayat_id'],
            ))
            for saved in saved_documents:
                g.db.execute("""
                    INSERT INTO budget_documents (
                        budget_record_id, original_filename, stored_filename,
                        content_type, file_size
                    ) VALUES (?, ?, ?, ?, ?)
                """, (
                    record_id, saved['original_filename'], saved['stored_filename'],
                    saved['content_type'], saved['file_size'],
                ))
            g.db.commit()
        except sqlite3.Error:
            g.db.rollback()
            for saved in saved_documents:
                cleanup_officer_upload(saved['stored_filename'])
            app.logger.exception("Could not update officer budget record.")
            flash('The budget record could not be updated. Please try again.', 'danger')
            return render_officer_budget_management(record, request.form)

        updated_record = g.db.execute('SELECT project_name, is_published FROM budget_records WHERE id = ?', (record_id,)).fetchone()
        notify_administrators(
            f'budget:{record_id}:updated:{datetime.now().strftime("%Y%m%d%H%M%S")}', 'BUDGET_UPDATED',
            title=f'Budget transaction updated: {updated_record["project_name"]}',
            description='A Gram Panchayat officer updated a budget transaction.',
            related_type='budget', related_id=record_id,
            status='Published' if updated_record['is_published'] else 'Draft',
            link=url_for('admin_budget_records', _external=True),
        )
        if updated_record['is_published']:
            notify_panchayat_citizens(
                f'budget:{record_id}:updated:{datetime.now().strftime("%Y%m%d%H%M%S")}', 'PUBLIC_BUDGET_UPDATE',
                g.user['panchayat_id'], title=f'Budget information updated: {updated_record["project_name"]}',
                description='Published budget information for your Gram Panchayat was updated.',
                related_type='budget', related_id=record_id, preference='budget_updates',
                link=url_for('public_budget', _external=True),
            )
        flash('Budget record updated.', 'success')
        return redirect(url_for('officer_budget_management'))

    return render_officer_budget_management(editing_record=record)


@app.route('/officer/budget-record/<int:record_id>/publication', methods=['POST'])
@role_required('officer')
def update_officer_budget_publication(record_id):
    action = request.form.get('action')
    if action not in {'publish', 'unpublish'}:
        abort(400)
    updated = g.db.execute("""
        UPDATE budget_records
        SET is_published = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND panchayat_id = ?
    """, (1 if action == 'publish' else 0, record_id, g.user['panchayat_id']))
    if updated.rowcount != 1:
        abort(404)
    g.db.commit()
    if action == 'publish':
        record = g.db.execute('SELECT project_name FROM budget_records WHERE id = ?', (record_id,)).fetchone()
        notify_panchayat_citizens(
            f'budget:{record_id}:publication:{action}', 'BUDGET_PUBLISHED', g.user['panchayat_id'],
            title=f'Budget published: {record["project_name"]}',
            description='New public budget information is available for your Gram Panchayat.',
            related_type='budget', related_id=record_id, preference='budget_updates',
            link=url_for('public_budget', _external=True),
        )
        notify_administrators(
            f'budget:{record_id}:publication:{action}', 'BUDGET_PUBLISHED',
            title=f'Budget published: {record["project_name"]}',
            description='A Gram Panchayat officer published a budget transaction.',
            related_type='budget', related_id=record_id,
        )
    flash(
        'Budget record published for citizens.'
        if action == 'publish'
        else 'Budget record unpublished.',
        'success',
    )
    return redirect(url_for('officer_budget_management'))


def render_officer_scheme_management(editing_scheme=None, form_data=None):
    panchayat_id = g.user['panchayat_id']
    panchayat = g.db.execute(
        "SELECT * FROM panchayats WHERE id = ?", (panchayat_id,)
    ).fetchone()
    search_q = request.args.get('q', '').strip()
    category_filter = request.args.get('category', '').strip()
    status_filter = request.args.get('status', '').strip()
    page = max(request.args.get('page', type=int) or 1, 1)
    per_page = 10

    where = "WHERE gs.panchayat_id = ?"
    params = [panchayat_id]
    if search_q:
        where += " AND (gs.scheme_name LIKE ? OR gs.description LIKE ?)"
        params.extend((f"%{search_q}%", f"%{search_q}%"))
    if category_filter in SCHEME_CATEGORIES:
        where += " AND gs.category = ?"
        params.append(category_filter)
    if status_filter == 'published':
        where += " AND gs.is_published = 1"
    elif status_filter == 'unpublished':
        where += " AND gs.is_published = 0"

    total_count = g.db.execute(
        f"SELECT COUNT(*) FROM government_schemes gs {where}", params
    ).fetchone()[0]
    total_pages = max((total_count + per_page - 1) // per_page, 1)
    page = min(page, total_pages)
    schemes = g.db.execute(
        f"""
        SELECT gs.*, u.name AS officer_name
        FROM government_schemes gs
        JOIN users u ON u.id = gs.created_by_officer_id
        {where}
        ORDER BY gs.updated_at DESC, gs.id DESC
        LIMIT ? OFFSET ?
        """,
        params + [per_page, (page - 1) * per_page],
    ).fetchall()

    return render_template(
        'officer/scheme_management.html',
        panchayat=panchayat,
        schemes=schemes,
        editing_scheme=editing_scheme,
        form_data=form_data or {},
        category_options=SCHEME_CATEGORIES,
        search_q=search_q,
        category_filter=category_filter,
        status_filter=status_filter,
        page=page,
        total_pages=total_pages,
    )


@app.route('/officer/scheme-management', methods=['GET', 'POST'])
@role_required('officer')
def officer_scheme_management():
    if not g.user['panchayat_id']:
        flash('Your officer account is not assigned to a Gram Panchayat.', 'danger')
        return redirect(url_for('officer_dashboard'))

    if request.method == 'POST':
        saved_poster = None
        saved_document = None
        try:
            values = scheme_form_values()
            saved_poster = save_officer_upload(
                request.files.get('poster'),
                'scheme_poster',
                {'.jpg', '.jpeg', '.png', '.webp'},
            )
            saved_document = save_officer_upload(
                request.files.get('scheme_document'),
                'scheme_document',
                {'.pdf', '.jpg', '.jpeg', '.png', '.webp'},
            )
        except (ValueError, OSError) as error:
            if saved_poster:
                cleanup_officer_upload(saved_poster['stored_filename'])
            if saved_document:
                cleanup_officer_upload(saved_document['stored_filename'])
            flash(str(error), 'warning')
            return render_officer_scheme_management(form_data=request.form)

        try:
            g.db.execute('BEGIN IMMEDIATE')
            cursor = g.db.execute("""
                INSERT INTO government_schemes (
                    panchayat_id, created_by_officer_id, scheme_name, ministry,
                    category, description, benefits, eligibility_criteria_json,
                    eligibility_criteria_text, documents_required,
                    apply_url_or_guidance, official_url, official_url_label,
                    poster_filename, poster_url, document_filename, document_url,
                    is_published
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                g.user['panchayat_id'], g.user['id'], values['scheme_name'],
                values['department_name'], values['category'], values['description'],
                values['benefits'],
                json.dumps({'description': values['eligibility_criteria']}),
                values['eligibility_criteria'], values['required_documents'],
                values['application_procedure'], values['official_url'],
                'Apply Now',
                saved_poster['original_filename'] if saved_poster else None,
                saved_poster['url'] if saved_poster else None,
                saved_document['original_filename'] if saved_document else None,
                saved_document['url'] if saved_document else None,
                1 if request.form.get('publish_now') == '1' else 0,
            ))
            g.db.commit()
        except sqlite3.Error:
            g.db.rollback()
            if saved_poster:
                cleanup_officer_upload(saved_poster['stored_filename'])
            if saved_document:
                cleanup_officer_upload(saved_document['stored_filename'])
            app.logger.exception("Could not save officer scheme.")
            flash('The scheme could not be saved. Please try again.', 'danger')
            return render_officer_scheme_management(form_data=request.form)

        scheme_id = cursor.lastrowid
        scheme = g.db.execute('SELECT scheme_name, is_published FROM government_schemes WHERE id = ?', (scheme_id,)).fetchone()
        if scheme['is_published']:
            notify_panchayat_citizens(
                f'scheme:{scheme_id}:published', 'SCHEME_PUBLISHED', g.user['panchayat_id'],
                title=f'Government scheme published: {scheme["scheme_name"]}',
                description='A new government scheme is available for citizens in your Gram Panchayat.',
                related_type='scheme', related_id=scheme_id, preference='scheme_updates',
                link=url_for('public_schemes', _external=True),
            )
        notify_administrators(
            f'scheme:{scheme_id}:created', 'SCHEME_CREATED',
            title=f'Government scheme created: {scheme["scheme_name"]}',
            description='A Gram Panchayat officer created a government scheme record.',
            related_type='scheme', related_id=scheme_id,
            status='Published' if scheme['is_published'] else 'Draft',
            link=url_for('admin_scheme_records', _external=True),
        )
        flash('Government scheme saved successfully.', 'success')
        return redirect(url_for('officer_scheme_management'))

    return render_officer_scheme_management()


@app.route('/officer/scheme/<int:scheme_id>/edit', methods=['GET', 'POST'])
@role_required('officer')
def edit_officer_scheme(scheme_id):
    scheme = g.db.execute("""
        SELECT * FROM government_schemes
        WHERE id = ? AND panchayat_id = ?
    """, (scheme_id, g.user['panchayat_id'])).fetchone()
    if not scheme:
        abort(404)

    if request.method == 'POST':
        saved_poster = None
        saved_document = None
        try:
            values = scheme_form_values()
            saved_poster = save_officer_upload(
                request.files.get('poster'),
                'scheme_poster',
                {'.jpg', '.jpeg', '.png', '.webp'},
            )
            saved_document = save_officer_upload(
                request.files.get('scheme_document'),
                'scheme_document',
                {'.pdf', '.jpg', '.jpeg', '.png', '.webp'},
            )
        except (ValueError, OSError) as error:
            if saved_poster:
                cleanup_officer_upload(saved_poster['stored_filename'])
            if saved_document:
                cleanup_officer_upload(saved_document['stored_filename'])
            flash(str(error), 'warning')
            return render_officer_scheme_management(scheme, request.form)

        try:
            g.db.execute('BEGIN IMMEDIATE')
            published = 1 if request.form.get('publish_now') == '1' else scheme['is_published']
            g.db.execute("""
                UPDATE government_schemes
                SET scheme_name = ?, ministry = ?, category = ?, description = ?,
                    benefits = ?, eligibility_criteria_json = ?, eligibility_criteria_text = ?,
                    documents_required = ?, apply_url_or_guidance = ?,
                    official_url = ?, official_url_label = ?,
                    poster_filename = ?, poster_url = ?,
                    document_filename = ?, document_url = ?,
                    is_published = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND panchayat_id = ?
            """, (
                values['scheme_name'], values['department_name'],
                values['category'], values['description'],
                values['benefits'],
                json.dumps({'description': values['eligibility_criteria']}),
                values['eligibility_criteria'], values['required_documents'],
                values['application_procedure'], values['official_url'], 'Apply Now',
                saved_poster['original_filename'] if saved_poster else scheme['poster_filename'],
                saved_poster['url'] if saved_poster else scheme['poster_url'],
                saved_document['original_filename'] if saved_document else scheme['document_filename'],
                saved_document['url'] if saved_document else scheme['document_url'],
                published, scheme_id, g.user['panchayat_id'],
            ))
            g.db.commit()
        except sqlite3.Error:
            g.db.rollback()
            if saved_poster:
                cleanup_officer_upload(saved_poster['stored_filename'])
            if saved_document:
                cleanup_officer_upload(saved_document['stored_filename'])
            app.logger.exception("Could not update officer scheme.")
            flash('The scheme could not be updated. Please try again.', 'danger')
            return render_officer_scheme_management(scheme, request.form)

        if saved_poster and scheme['poster_url']:
            cleanup_officer_upload(os.path.basename(urlsplit(scheme['poster_url']).path))
        if saved_document and scheme['document_url']:
            cleanup_officer_upload(os.path.basename(urlsplit(scheme['document_url']).path))
        updated_scheme = g.db.execute('SELECT scheme_name, is_published FROM government_schemes WHERE id = ?', (scheme_id,)).fetchone()
        if updated_scheme['is_published']:
            notify_panchayat_citizens(
                f'scheme:{scheme_id}:updated:{datetime.now().strftime("%Y%m%d%H%M%S")}', 'SCHEME_UPDATED',
                g.user['panchayat_id'], title=f'Scheme updated: {updated_scheme["scheme_name"]}',
                description='A published government scheme was updated.', related_type='scheme',
                related_id=scheme_id, preference='scheme_updates',
                link=url_for('public_schemes', _external=True),
            )
        flash('Government scheme updated.', 'success')
        return redirect(url_for('officer_scheme_management'))

    return render_officer_scheme_management(editing_scheme=scheme)


@app.route('/officer/scheme/<int:scheme_id>/publication', methods=['POST'])
@role_required('officer')
def update_officer_scheme_publication(scheme_id):
    action = request.form.get('action')
    if action not in {'publish', 'unpublish'}:
        abort(400)
    updated = g.db.execute("""
        UPDATE government_schemes
        SET is_published = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND panchayat_id = ?
    """, (1 if action == 'publish' else 0, scheme_id, g.user['panchayat_id']))
    if updated.rowcount != 1:
        abort(404)
    g.db.commit()
    if action == 'publish':
        scheme = g.db.execute('SELECT scheme_name FROM government_schemes WHERE id = ?', (scheme_id,)).fetchone()
        notify_panchayat_citizens(
            f'scheme:{scheme_id}:publication:{action}', 'SCHEME_PUBLISHED', g.user['panchayat_id'],
            title=f'Government scheme published: {scheme["scheme_name"]}',
            description='A government scheme is now available to citizens in your Gram Panchayat.',
            related_type='scheme', related_id=scheme_id, preference='scheme_updates',
            link=url_for('public_schemes', _external=True),
        )
        notify_administrators(
            f'scheme:{scheme_id}:publication:{action}', 'SCHEME_PUBLISHED',
            title=f'Government scheme published: {scheme["scheme_name"]}',
            description='A Gram Panchayat officer published a government scheme.',
            related_type='scheme', related_id=scheme_id,
        )
    else:
        scheme = g.db.execute('SELECT scheme_name FROM government_schemes WHERE id = ?', (scheme_id,)).fetchone()
        notify_administrators(
            f'scheme:{scheme_id}:publication:unpublish', 'SCHEME_UNPUBLISHED',
            title=f'Government scheme unpublished: {scheme["scheme_name"]}',
            description='A Gram Panchayat officer unpublished a government scheme.',
            related_type='scheme', related_id=scheme_id, status='Unpublished',
        )
    flash(
        'Government scheme published for citizens.'
        if action == 'publish'
        else 'Government scheme unpublished.',
        'success',
    )
    return redirect(url_for('officer_scheme_management'))





















@app.route('/login/district', methods=['GET', 'POST'])
def district_login():
    # Keep the historical URL as a compatibility redirect, but use the single
    # staff authentication flow with password + mandatory email OTP.
    return redirect(url_for('login_staff'))


def district_complaint_for_user(complaint_id):
    complaint = g.db.execute("""
        SELECT e.*, c.tracking_id, c.title, c.description, c.category, c.subcategory,
               c.panchayat_id, c.location_address, c.photo_url, c.resolution_notes,
               c.resolution_photo_url, c.workflow_status, c.status AS complaint_status,
               c.assigned_officer_id,
               p.name AS panchayat_name, p.district,
               citizen.name AS citizen_name, citizen.email AS citizen_email,
               officer.name AS officer_name, officer.email AS officer_email
        FROM complaint_escalations e
        JOIN complaints c ON c.id = e.complaint_id
        JOIN panchayats p ON p.id = c.panchayat_id
        JOIN users citizen ON citizen.id = e.citizen_id
        LEFT JOIN users officer ON officer.id = e.gp_officer_id
        WHERE e.complaint_id = ?
        ORDER BY e.created_at DESC, e.id DESC
        LIMIT 1
    """, (complaint_id,)).fetchone()
    if not complaint:
        return None
    if g.user['role'] == 'admin':
        return complaint
    if g.user['role'] != 'district_officer' or not g.user['district_officer_district_id']:
        return None
    if g.user['district_officer_district_id'] != district_slug(complaint['district']):
        return None
    return complaint


@app.route('/district/dashboard')
@district_officer_required
def district_dashboard():
    assigned_district = None
    if g.user['role'] == 'district_officer':
        assigned_district = g.db.execute(
            'SELECT id, name FROM districts WHERE id = ? AND active = 1',
            (g.user['district_officer_district_id'],),
        ).fetchone()
        if not assigned_district:
            assigned_district = g.db.execute(
                'SELECT ? AS id, district AS name FROM panchayats WHERE district = ? LIMIT 1',
                (g.user['district_officer_district_id'], g.user['district_officer_district_id']),
            ).fetchone()
        if not assigned_district:
            flash('Your District Officer account has no valid district assignment.', 'danger')
            return render_template(
                'district/dashboard.html', escalations=[], officer_history=[],
                panchayats=[], district_officers=[], assigned_district=None,
                bill_status_counts={},
                total_escalated=0, pending_investigations=0, reassigned_count=0,
                closed_count=0,
            )

    escalation_sql = """
        SELECT e.*, c.tracking_id, c.title, c.category, c.workflow_status, p.name AS panchayat_name,
               p.district, citizen.name AS citizen_name, officer.name AS officer_name
        FROM complaint_escalations e
        JOIN complaints c ON c.id = e.complaint_id
        JOIN panchayats p ON p.id = c.panchayat_id
        JOIN users citizen ON citizen.id = e.citizen_id
        LEFT JOIN users officer ON officer.id = e.gp_officer_id
    """
    escalation_params = []
    if assigned_district:
        escalation_sql += ' WHERE p.district = ? '
        escalation_params.append(assigned_district['name'])
    escalation_sql += ' ORDER BY CASE e.status WHEN \'Escalated\' THEN 0 WHEN \'Under Investigation\' THEN 1 ELSE 2 END, e.created_at DESC'
    escalations = g.db.execute(escalation_sql, escalation_params).fetchall()

    panchayat_sql = """
        SELECT p.*, (SELECT COUNT(*) FROM complaints c
                     WHERE c.panchayat_id = p.id AND c.status != 'DUPLICATE') AS complaint_count
        FROM panchayats p
    """
    panchayat_params = []
    if assigned_district:
        panchayat_sql += ' WHERE district = ?'
        panchayat_params.append(assigned_district['name'])
    panchayat_sql += ' ORDER BY name'
    panchayats = g.db.execute(panchayat_sql, panchayat_params).fetchall()
    panchayat_ids = [row['id'] for row in panchayats]
    district_officers = []
    if panchayat_ids:
        placeholders = ','.join('?' for _ in panchayat_ids)
        district_officers = g.db.execute(
            f"SELECT id, name, email, designation, account_status FROM users WHERE role = 'officer' AND panchayat_id IN ({placeholders}) ORDER BY name",
            panchayat_ids,
        ).fetchall()
    elif not assigned_district:
        district_officers = g.db.execute(
            "SELECT id, name, email, designation, account_status FROM users WHERE role = 'officer' ORDER BY name"
        ).fetchall()

    bill_sql = """
        SELECT b.status, COUNT(*) AS total
        FROM budget_bill_submissions b
        JOIN panchayats p ON p.id = b.panchayat_id
    """
    bill_params = []
    if assigned_district:
        bill_sql += ' WHERE p.district = ? '
        bill_params.append(assigned_district['name'])
    bill_sql += ' GROUP BY b.status'
    bill_status_counts = {row['status']: row['total'] for row in g.db.execute(bill_sql, bill_params).fetchall()}

    officer_history_map = {}
    for e in escalations:
        if e['gp_officer_id']:
            key = e['gp_officer_id']
            entry = officer_history_map.setdefault(key, {
                'officer_name': e['officer_name'] or f'Officer #{key}',
                'escalated_count': 0,
                'closed_count': 0,
                'warnings_count': 0,
            })
            entry['escalated_count'] += 1
            if e['status'] == 'Closed':
                entry['closed_count'] += 1
            if e['administrative_action'] in {'Official Warning', 'Disciplinary Proceedings Initiated'}:
                entry['warnings_count'] += 1
    officer_history = sorted(officer_history_map.values(), key=lambda x: x['escalated_count'], reverse=True)

    return render_template(
        'district/dashboard.html',
        escalations=escalations,
        panchayats=panchayats,
        district_officers=district_officers,
        assigned_district=assigned_district,
        bill_status_counts=bill_status_counts,
        total_escalated=len(escalations),
        pending_investigations=sum(1 for e in escalations if e['status'] in {'Escalated', 'Under Investigation'}),
        reassigned_count=sum(1 for e in escalations if e['status'] == 'Reassigned'),
        closed_count=sum(1 for e in escalations if e['status'] in {'Closed', 'Rejected', 'Resolved'}),
        officer_history=officer_history,
    )


@app.route('/district/complaints/<int:complaint_id>')
@district_officer_required
def district_complaint_detail(complaint_id):
    escalation = district_complaint_for_user(complaint_id)
    if not escalation:
        abort(404)
    evidence = g.db.execute(
        'SELECT r.*, u.name AS officer_name FROM repair_evidence r JOIN users u ON u.id = r.officer_id WHERE r.complaint_id = ? ORDER BY r.created_at DESC, r.id DESC',
        (complaint_id,),
    ).fetchall()
    repair_materials_by_evidence = load_repair_materials_map(complaint_id)
    complaint_evidence_items = g.db.execute(
        'SELECT id, evidence_type, original_filename, content_type, file_size, created_at FROM complaint_evidence WHERE complaint_id = ? ORDER BY id ASC',
        (complaint_id,),
    ).fetchall()
    reopenings = g.db.execute(
        'SELECT * FROM complaint_reopenings WHERE complaint_id = ? ORDER BY created_at DESC',
        (complaint_id,),
    ).fetchall()
    history = g.db.execute(
        'SELECT h.*, u.name AS actor_name, u.role AS actor_role FROM complaint_history h LEFT JOIN users u ON u.id = h.actor_id WHERE h.complaint_id = ? ORDER BY h.created_at ASC, h.id ASC',
        (complaint_id,),
    ).fetchall()
    explanations = g.db.execute(
        'SELECT x.*, u.name AS officer_name FROM officer_explanations x JOIN users u ON u.id = x.officer_id WHERE x.escalation_id = ? ORDER BY x.created_at DESC',
        (escalation['id'],),
    ).fetchall()
    inspections = g.db.execute(
        'SELECT i.*, u.name AS assigned_by_name FROM independent_inspections i JOIN users u ON u.id = i.assigned_by WHERE i.escalation_id = ? ORDER BY i.created_at DESC',
        (escalation['id'],),
    ).fetchall()
    audit_log = g.db.execute(
        'SELECT a.*, u.name AS district_officer_name FROM district_action_audit a JOIN users u ON u.id = a.district_officer_id WHERE a.escalation_id = ? ORDER BY a.created_at DESC, a.id DESC',
        (escalation['id'],),
    ).fetchall()
    officers = g.db.execute(
        'SELECT id, name, email FROM users WHERE role = ? AND panchayat_id = ? AND account_status = ? ORDER BY name',
        ('officer', escalation['panchayat_id'], 'active'),
    ).fetchall()
    return render_template(
        'district/complaint_detail.html',
        escalation=escalation,
        evidence=evidence,
        repair_materials_by_evidence=repair_materials_by_evidence,
        complaint_evidence_items=complaint_evidence_items,
        reopenings=reopenings,
        history=history,
        explanations=explanations,
        inspections=inspections,
        audit_log=audit_log,
        officers=officers,
    )


@app.route('/district/complaints/<int:complaint_id>/action', methods=['POST'])
@district_officer_required
def district_complaint_action(complaint_id):
    escalation = district_complaint_for_user(complaint_id)
    if not escalation:
        abort(404)
    action = request.form.get('action', '').strip()
    remarks = request.form.get('remarks', '').strip()
    reason = request.form.get('reason', '').strip() or remarks
    decision = request.form.get('decision', '').strip()
    findings = request.form.get('findings', '').strip()

    require_remarks_actions = {
        'reject_evidence', 'reject_escalation', 'order_repair',
        'request_explanation', 'issue_warning', 'initiate_disciplinary',
        'record_findings', 'close',
    }
    if action in require_remarks_actions and not remarks:
        flash('Reason and remarks are required for this District Officer action.', 'warning')
        return redirect(url_for('district_complaint_detail', complaint_id=complaint_id))

    supporting_doc = None
    try:
        supporting_doc = save_accountability_document(request.files.get('supporting_document'), 'district_doc')
    except ValueError as error:
        flash(str(error), 'warning')
        return redirect(url_for('district_complaint_detail', complaint_id=complaint_id))

    old_status = escalation['workflow_status'] or 'Escalated'
    new_workflow = old_status
    escalation_status = escalation['status']
    administrative_action = escalation['administrative_action']
    action_labels = {
        'approve_repair': 'Approve Completed Work',
        'order_repair': 'Order Repair Work Again',
        'reassign': 'Reassign Complaint',
        'issue_warning': 'Official Warning Issued',
        'initiate_disciplinary': 'Disciplinary Proceedings Initiated',
        'reject_escalation': 'Escalation Rejected',
        'reject_evidence': 'Evidence Rejected',
        'request_explanation': 'Explanation Requested',
        'assign_inspection': 'Independent Inspection Assigned',
        'record_findings': 'Investigation Findings Recorded',
        'close': 'Case Closed',
    }
    action_text = action_labels.get(action, action)
    officer_email_event = None
    officer_email_title = None
    officer_email_desc = None
    reassigned_officer_id = None

    if action == 'approve_repair':
        g.db.execute(
            "UPDATE repair_evidence SET verification_status = 'Approved' WHERE id = (SELECT id FROM repair_evidence WHERE complaint_id = ? ORDER BY created_at DESC LIMIT 1)",
            (complaint_id,),
        )
        new_workflow, escalation_status = 'Resolved', 'Resolved'
        decision = decision or 'Approved Completed Work'
    elif action == 'reject_evidence':
        g.db.execute(
            "UPDATE repair_evidence SET verification_status = 'Rejected' WHERE id = (SELECT id FROM repair_evidence WHERE complaint_id = ? ORDER BY created_at DESC LIMIT 1)",
            (complaint_id,),
        )
        new_workflow, escalation_status = 'Reopened', 'Under Investigation'
        decision = decision or 'Evidence Rejected'
        officer_email_event = 'REWORK_ORDERED'
        officer_email_title = f'Repair evidence rejected: {escalation["tracking_id"]}'
        officer_email_desc = f'The District Officer rejected submitted repair evidence. Remarks: {remarks}'
    elif action == 'reject_escalation':
        new_workflow, escalation_status = 'Resolved', 'Rejected'
        decision = decision or 'Escalation Rejected'
    elif action == 'order_repair':
        new_workflow, escalation_status = 'Reopened', 'Under Investigation'
        decision = decision or 'Rework Ordered'
        officer_email_event = 'REWORK_ORDERED'
        officer_email_title = f'Rework ordered: {escalation["tracking_id"]}'
        officer_email_desc = f'The District Officer ordered the repair work to be done again. Remarks: {remarks}'
    elif action == 'request_explanation':
        new_workflow, escalation_status = 'Under Investigation', 'Under Investigation'
        decision = decision or 'Explanation Requested'
        officer_email_event = 'EXPLANATION_REQUESTED'
        officer_email_title = f'Explanation requested: {escalation["tracking_id"]}'
        officer_email_desc = f'The District Officer requested your written explanation for escalation {escalation["escalation_tracking_id"]}. Remarks: {remarks}'
    elif action == 'issue_warning':
        new_workflow, escalation_status = 'Under Investigation', 'Under Investigation'
        administrative_action = 'Official Warning'
        decision = decision or 'Official Warning'
        officer_email_event = 'OFFICIAL_WARNING'
        officer_email_title = f'Official warning issued: {escalation["tracking_id"]}'
        officer_email_desc = f'The District Officer issued an official warning regarding escalation {escalation["escalation_tracking_id"]}. Remarks: {remarks}'
    elif action == 'initiate_disciplinary':
        new_workflow, escalation_status = 'Under Investigation', 'Under Investigation'
        administrative_action = 'Disciplinary Proceedings Initiated'
        decision = decision or 'Disciplinary Proceedings Initiated'
        officer_email_event = 'DISCIPLINARY_INITIATED'
        officer_email_title = f'Disciplinary proceedings initiated: {escalation["tracking_id"]}'
        officer_email_desc = f'The District Officer initiated disciplinary proceedings regarding escalation {escalation["escalation_tracking_id"]}. Remarks: {remarks}'
    elif action == 'assign_inspection':
        inspector_name = request.form.get('inspector_name', '').strip()
        inspector_contact = request.form.get('inspector_contact', '').strip()
        inspection_date = request.form.get('inspection_date', '').strip()
        if not inspector_name:
            cleanup_accountability_files(supporting_doc)
            flash('Enter the independent inspector name.', 'warning')
            return redirect(url_for('district_complaint_detail', complaint_id=complaint_id))
        g.db.execute("""
            INSERT INTO independent_inspections (
                escalation_id, complaint_id, assigned_by, inspector_name,
                inspector_contact, inspection_date, scope_notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            escalation['id'], complaint_id, g.user['id'],
            inspector_name, inspector_contact or None, inspection_date or None,
            remarks or None,
        ))
        new_workflow, escalation_status = 'Under Investigation', 'Under Investigation'
        decision = decision or f'Independent Inspection Assigned ({inspector_name})'
    elif action == 'record_findings':
        g.db.execute(
            'UPDATE complaint_escalations SET investigation_findings = ? WHERE id = ?',
            (findings or remarks, escalation['id']),
        )
        new_workflow, escalation_status = 'Under Investigation', 'Under Investigation'
        decision = decision or 'Investigation Findings Recorded'
    elif action == 'reassign':
        reassigned_officer_id = request.form.get('officer_id', type=int)
        valid_officer = g.db.execute(
            'SELECT id, name, email FROM users WHERE id = ? AND role = ? AND panchayat_id = ? AND account_status = ?',
            (reassigned_officer_id, 'officer', escalation['panchayat_id'], 'active'),
        ).fetchone() if reassigned_officer_id else None
        if not valid_officer:
            cleanup_accountability_files(supporting_doc)
            flash('Select an active GP officer in the complaint Panchayat.', 'warning')
            return redirect(url_for('district_complaint_detail', complaint_id=complaint_id))
        g.db.execute(
            'UPDATE complaints SET assigned_officer_id = ?, workflow_status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?',
            (reassigned_officer_id, 'Reassigned', complaint_id),
        )
        new_workflow, escalation_status = 'Reassigned', 'Reassigned'
        decision = decision or f'Reassigned to {valid_officer["name"]}'
        notification_service.send_notification(
            valid_officer['id'], 'Complaint Reassigned',
            f'Complaint {escalation["tracking_id"]} was reassigned to you for repair.',
            f'/officer/complaint/{complaint_id}', 'warning',
        )
    elif action == 'close':
        if decision not in {'Resolved', 'Rejected'}:
            cleanup_accountability_files(supporting_doc)
            flash('Select a final investigation decision before closing.', 'warning')
            return redirect(url_for('district_complaint_detail', complaint_id=complaint_id))
        new_workflow, escalation_status = decision, 'Closed'
    else:
        cleanup_accountability_files(supporting_doc)
        flash('Select a valid District Officer action.', 'warning')
        return redirect(url_for('district_complaint_detail', complaint_id=complaint_id))

    g.db.execute("""
        UPDATE complaint_escalations
        SET status = ?,
            investigation_decision = COALESCE(?, investigation_decision),
            action_taken = ?,
            administrative_action = COALESCE(?, administrative_action),
            verifier_remarks = ?,
            closed_at = CASE WHEN ? = 'Closed' THEN CURRENT_TIMESTAMP ELSE closed_at END,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (
        escalation_status, decision or None, action_text,
        administrative_action, remarks or None, escalation_status, escalation['id'],
    ))
    if action != 'reassign':
        g.db.execute(
            "UPDATE complaints SET workflow_status = ?, status = CASE WHEN ? IN ('approve_repair', 'reject_escalation') THEN 'Resolved' ELSE status END, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (new_workflow, action, complaint_id),
        )
    g.db.execute("""
        INSERT INTO district_action_audit (
            escalation_id, complaint_id, district_officer_id, action_type,
            decision, reason, remarks,
            supporting_document_filename, supporting_document_content_type
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        escalation['id'], complaint_id, g.user['id'], action_text,
        decision or None, reason or None, remarks or None,
        supporting_doc['filename'] if supporting_doc else None,
        supporting_doc['content_type'] if supporting_doc else None,
    ))
    write_complaint_history(complaint_id, g.user['id'], f'District Officer: {action_text}', old_status, new_workflow, remarks)
    g.db.commit()

    # Notify reassigned officer
    if action == 'reassign' and reassigned_officer_id:
        reassigned_recipient = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (reassigned_officer_id,)).fetchone()
        queue_email_notification(
            f'complaint:{complaint_id}:district-reassigned:{reassigned_officer_id}:{uuid.uuid4().hex[:8]}',
            'COMPLAINT_REASSIGNED', reassigned_recipient,
            title=f'Complaint reassigned: {escalation["tracking_id"]}',
            description='The District Officer reassigned this complaint to you for repair follow-up.',
            related_type='complaint', related_id=complaint_id, status='Reassigned', reason=remarks,
            link=url_for('officer_complaint_detail', complaint_id=complaint_id, _external=True),
        )

    # Notify responsible GP officer for explanation requests, rework, warnings, disciplinary action
    if officer_email_event and escalation['gp_officer_id']:
        notification_service.send_notification(
            escalation['gp_officer_id'],
            officer_email_title,
            officer_email_desc,
            f'/officer/complaint/{complaint_id}',
            'warning',
        )
        gp_officer_recipient = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (escalation['gp_officer_id'],)).fetchone()
        queue_email_notification(
            f'complaint:{complaint_id}:officer-action:{action}:{uuid.uuid4().hex[:8]}',
            officer_email_event, gp_officer_recipient,
            title=officer_email_title,
            description=officer_email_desc,
            related_type='complaint', related_id=complaint_id, status=escalation_status, reason=remarks,
            link=url_for('officer_complaint_detail', complaint_id=complaint_id, _external=True),
        )

    # Notify citizen
    notification_service.send_notification(
        escalation['citizen_id'],
        'District Officer Decision',
        f'District Officer updated complaint {escalation["tracking_id"]}: {action_text}.',
        f'/complaint/{complaint_id}',
        'status_change',
    )
    citizen_recipient = g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (escalation['citizen_id'],)).fetchone()
    queue_email_notification(
        f'complaint:{complaint_id}:district-action:{escalation["id"]}:{action}:{uuid.uuid4().hex[:8]}',
        'DISTRICT_ACTION', citizen_recipient,
        title=f'District Officer update: {escalation["tracking_id"]}',
        description=f'The District Officer recorded the action “{action_text}”.',
        related_type='complaint', related_id=complaint_id, status=escalation_status,
        reason=remarks, link=url_for('view_complaint', complaint_id=complaint_id, _external=True),
    )

    notify_administrators(
        f'complaint:{complaint_id}:district-action:{escalation["id"]}:{action}:{uuid.uuid4().hex[:8]}',
        'DISTRICT_ACTION',
        title=f'District Officer action: {escalation["tracking_id"]}',
        description=f'The District Officer recorded {action_text} on an escalated complaint.',
        related_type='complaint', related_id=complaint_id, status=escalation_status, reason=remarks,
    )
    flash('District Officer action recorded in the immutable audit log and complaint history.', 'success')
    return redirect(url_for('district_complaint_detail', complaint_id=complaint_id))


@app.route('/officer/escalation/<int:escalation_id>/explanation', methods=['POST'])
@role_required('officer')
def officer_escalation_explanation(escalation_id):
    explanation = request.form.get('explanation', '').strip()
    escalation = g.db.execute(
        'SELECT * FROM complaint_escalations WHERE id = ? AND gp_officer_id = ?',
        (escalation_id, g.user['id']),
    ).fetchone()
    if not escalation:
        abort(404)
    if not explanation:
        flash('Provide an explanation for the District Officer.', 'warning')
    else:
        g.db.execute(
            'INSERT INTO officer_explanations (escalation_id, officer_id, explanation, requested_by) VALUES (?, ?, ?, ?)',
            (escalation_id, g.user['id'], explanation, g.user['id']),
        )
        write_complaint_history(
            escalation['complaint_id'], g.user['id'],
            'Officer Explanation Submitted',
            'Under Investigation', 'Under Investigation', explanation,
        )
        g.db.commit()
        if escalation['district_officer_id']:
            notification_service.send_notification(
                escalation['district_officer_id'],
                'Officer Explanation Submitted',
                f'GP Officer submitted an explanation for escalation {escalation["escalation_tracking_id"]}.',
                f'/district/complaints/{escalation["complaint_id"]}',
                'status_change',
            )
        flash('Officer explanation submitted.', 'success')
    return redirect(url_for('officer_complaint_detail', complaint_id=escalation['complaint_id']))


# -------------------------------------------------------------
# Admin Routes
# -------------------------------------------------------------
@app.route('/admin/dashboard')
@role_required('admin')
def admin_dashboard():
    cursor = g.db.cursor()

    # High-level KPIs
    cursor.execute("SELECT COUNT(*) FROM panchayats")
    panchayats_count = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM users WHERE role = 'officer'")
    officers_count = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM users WHERE role = 'citizen'")
    citizens_count = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM complaints")
    total_complaints = cursor.fetchone()[0]

    active_complaints = cursor.execute("""
        SELECT COUNT(*) FROM complaints WHERE status != 'DUPLICATE'
    """).fetchone()[0]
    pending_complaints = cursor.execute("""
        SELECT COUNT(*) FROM complaints WHERE status IN ('Pending', 'Assigned')
    """).fetchone()[0]
    in_progress_complaints = cursor.execute("""
        SELECT COUNT(*) FROM complaints WHERE status = 'In Progress'
    """).fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM complaints WHERE status = 'Resolved'")
    resolved_complaints = cursor.fetchone()[0]
    duplicate_complaints = cursor.execute("""
        SELECT COUNT(*) FROM complaints WHERE status = 'DUPLICATE'
    """).fetchone()[0]
    pending_duplicate_reviews = cursor.execute("""
        SELECT COUNT(*) FROM duplicate_reports WHERE report_status = 'PENDING'
    """).fetchone()[0]

    email_notification_stats = cursor.execute("""
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN delivery_status = 'SENT' THEN 1 ELSE 0 END) AS sent,
               SUM(CASE WHEN delivery_status = 'PENDING' THEN 1 ELSE 0 END) AS pending,
               SUM(CASE WHEN delivery_status = 'FAILED' THEN 1 ELSE 0 END) AS failed
        FROM complaint_email_notifications
    """).fetchone()
    recent_email_notifications = cursor.execute("""
        SELECT n.delivery_status, n.recipient_email, n.created_at,
               c.tracking_id, c.category
        FROM complaint_email_notifications n
        JOIN complaints c ON c.id = n.complaint_id
        ORDER BY n.created_at DESC
        LIMIT 5
    """).fetchall()

    cursor.execute("SELECT SUM(sanctioned_amount), SUM(expenditure_amount) FROM development_projects")
    b_stats = cursor.fetchone()
    total_sanctioned = b_stats[0] or 0.0
    total_spent = b_stats[1] or 0.0

    # Panchayat-level performance: show active panchayats
    cursor.execute("""
        SELECT p.*,
               (SELECT COUNT(*) FROM complaints c
                WHERE c.panchayat_id = p.id AND c.status != 'DUPLICATE') as complaint_count,
               (SELECT COUNT(*) FROM complaints c WHERE c.panchayat_id = p.id AND c.status = 'Resolved') as resolved_count,
               (SELECT COUNT(*) FROM complaints c
                WHERE c.panchayat_id = p.id AND c.status = 'DUPLICATE') as duplicate_count,
               (SELECT COUNT(*) FROM development_projects dp WHERE dp.panchayat_id = p.id) as project_count,
               (SELECT u.name FROM users u WHERE u.panchayat_id = p.id AND u.role = 'officer' LIMIT 1) as officer_name
        FROM panchayats p
        WHERE p.id IN (
            SELECT DISTINCT panchayat_id FROM complaints WHERE panchayat_id IS NOT NULL
            UNION
            SELECT DISTINCT panchayat_id FROM users WHERE panchayat_id IS NOT NULL
        )
        ORDER BY complaint_count DESC, p.name ASC
        LIMIT 15
    """)
    panchayats_table = cursor.fetchall()
    if not panchayats_table:
        cursor.execute("""
            SELECT *, 0 as complaint_count, 0 as resolved_count, 0 as duplicate_count,
                   0 as project_count, NULL as officer_name
            FROM panchayats WHERE state='Karnataka' ORDER BY name ASC LIMIT 10
        """)
        panchayats_table = cursor.fetchall()

    # Recent complaints across platform
    cursor.execute("""
        SELECT c.*, p.name as panchayat_name, u.name as citizen_name,
               officer.name as assigned_officer_name,
               ia.status AS image_analysis_status,
               ia.detected_issue AS ai_detected_issue,
               ia.severity AS ai_severity,
               ia.verification_status AS ai_verification_status
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        JOIN users u ON c.citizen_id = u.id
        LEFT JOIN users officer ON c.assigned_officer_id = officer.id
        LEFT JOIN complaint_image_analyses ia ON ia.complaint_id = c.id
        ORDER BY c.created_at DESC
        LIMIT 6
    """)
    recent_complaints = cursor.fetchall()

    return render_template(
        'admin/dashboard.html',
        panchayats_count=panchayats_count,
        officers_count=officers_count,
        citizens_count=citizens_count,
        total_complaints=total_complaints,
        active_complaints=active_complaints,
        pending_complaints=pending_complaints,
        in_progress_complaints=in_progress_complaints,
        resolved_complaints=resolved_complaints,
        duplicate_complaints=duplicate_complaints,
        pending_duplicate_reviews=pending_duplicate_reviews,
        resolution_rate=int((resolved_complaints / active_complaints * 100)) if active_complaints else 0,
        total_sanctioned=total_sanctioned,
        total_spent=total_spent,
        panchayats_table=panchayats_table,
        recent_complaints=recent_complaints,
        email_notification_stats=email_notification_stats,
        recent_email_notifications=recent_email_notifications
    )

@app.route('/admin/complaints/<int:complaint_id>/officers')
@role_required('admin')
def admin_complaint_officers(complaint_id):
    complaint = g.db.execute("""
        SELECT c.id, c.tracking_id, c.panchayat_id, p.name AS panchayat_name
        FROM complaints c
        JOIN panchayats p ON p.id = c.panchayat_id
        WHERE c.id = ?
    """, (complaint_id,)).fetchone()
    if not complaint:
        return jsonify({'error': 'Complaint not found.'}), 404

    officers = g.db.execute("""
        SELECT id, name, email
        FROM users
        WHERE role = 'officer' AND panchayat_id = ?
        ORDER BY name ASC
    """, (complaint['panchayat_id'],)).fetchall()

    return jsonify({
        'complaint_id': complaint['id'],
        'tracking_id': complaint['tracking_id'],
        'panchayat_name': complaint['panchayat_name'],
        'officers': [dict(officer) for officer in officers]
    })

@app.route('/admin/complaints/<int:complaint_id>/assign', methods=['POST'])
@role_required('admin')
def admin_assign_complaint(complaint_id):
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'error': 'Send a valid JSON object.'}), 400
    officer_id = payload.get('officer_id')
    if isinstance(officer_id, bool) or not isinstance(officer_id, int) or officer_id <= 0:
        return jsonify({'error': 'Select a valid officer.'}), 400

    complaint = g.db.execute("""
        SELECT id, tracking_id, panchayat_id, status, assigned_officer_id
        FROM complaints
        WHERE id = ?
    """, (complaint_id,)).fetchone()
    if not complaint:
        return jsonify({'error': 'Complaint not found.'}), 404

    officer = g.db.execute("""
        SELECT id, name, email
        FROM users
        WHERE id = ? AND role = 'officer' AND panchayat_id = ?
    """, (officer_id, complaint['panchayat_id'])).fetchone()
    if not officer:
        return jsonify({'error': 'The selected officer does not belong to this complaint\'s Gram Panchayat.'}), 400

    old_status = complaint['status']
    g.db.execute("""
        UPDATE complaints
        SET assigned_officer_id = ?, status = 'Assigned', updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (officer_id, complaint_id))
    g.db.execute("""
        INSERT INTO complaint_logs (
            complaint_id, action_by_user_id, old_status, new_status, notes
        ) VALUES (?, ?, ?, 'Assigned', ?)
    """, (
        complaint_id, g.user['id'], old_status,
        f"Complaint assigned to officer {officer['name']} by administrator."
    ))
    g.db.commit()

    queue_email_notification(
        f'complaint:{complaint_id}:admin-assigned:{officer_id}:{datetime.now().strftime("%Y%m%d%H%M%S")}',
        'ADMIN_COMPLAINT_ASSIGNED', officer,
        title=f'Complaint assigned: {complaint["tracking_id"]}',
        description='An administrator assigned this complaint to you.',
        related_type='complaint', related_id=complaint_id, status='Assigned',
        link=url_for('officer_complaint_detail', complaint_id=complaint_id, _external=True),
    )
    citizen_recipient = g.db.execute('SELECT id, name, email FROM users WHERE id = (SELECT citizen_id FROM complaints WHERE id = ?)', (complaint_id,)).fetchone()
    if citizen_recipient:
        queue_email_notification(
            f'complaint:{complaint_id}:assigned-citizen:{officer_id}:{datetime.now().strftime("%Y%m%d%H%M%S")}',
            'COMPLAINT_ASSIGNED', citizen_recipient,
            title=f'Complaint assigned: {complaint["tracking_id"]}',
            description=f'Your complaint has been assigned to a Gram Panchayat Officer ({officer["name"]}).',
            related_type='complaint', related_id=complaint_id, status='Assigned',
            link=url_for('view_complaint', complaint_id=complaint_id, _external=True),
        )

    notification_service.send_notification(
        user_id=officer_id,
        title=f"Complaint Assigned: {complaint['tracking_id']}",
        message=f"Complaint {complaint['tracking_id']} has been assigned to you by an administrator.",
        link=f"/officer/complaint/{complaint_id}",
        notification_type="warning"
    )

    return jsonify({
        'success': True,
        'message': f"Complaint {complaint['tracking_id']} assigned to {officer['name']}.",
        'status': 'Assigned',
        'assigned_officer_name': officer['name']
    })

@app.route('/admin/complaints/<int:complaint_id>/delete', methods=['POST'])
@role_required('admin')
def admin_delete_complaint(complaint_id):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({'error': 'Send a valid JSON object.'}), 400
    confirmation_tracking_id = payload.get('tracking_id')
    if not isinstance(confirmation_tracking_id, str):
        return jsonify({'error': 'Enter the exact complaint tracking ID.'}), 400
    confirmation_tracking_id = confirmation_tracking_id.strip()

    complaint = g.db.execute(
        "SELECT * FROM complaints WHERE id = ?", (complaint_id,)
    ).fetchone()
    if not complaint:
        return jsonify({'error': 'Complaint not found.'}), 404
    if confirmation_tracking_id != complaint['tracking_id']:
        return jsonify({
            'error': 'Enter the exact complaint tracking ID to confirm deletion.'
        }), 400

    duplicate_reports = g.db.execute("""
        SELECT id FROM duplicate_reports
        WHERE duplicate_complaint_id = ? OR original_complaint_id = ?
        LIMIT 1
    """, (complaint_id, complaint_id)).fetchone()
    if duplicate_reports:
        return jsonify({
            'error': 'This complaint is linked to a duplicate report and cannot be deleted.'
        }), 409

    duplicate_target = g.db.execute("""
        SELECT id, tracking_id FROM complaints
        WHERE duplicate_of_complaint_id = ?
        LIMIT 1
    """, (complaint_id,)).fetchone()
    if duplicate_target:
        return jsonify({
            'error': 'This complaint is referenced as the original by another complaint.'
        }), 409

    deleted_citizen = (
        g.db.execute('SELECT id, name, email FROM users WHERE id = ?', (complaint['citizen_id'],)).fetchone()
        if 'citizen_id' in complaint.keys() else None
    )
    try:
        complaint_logs = g.db.execute("""
            SELECT cl.*, u.name AS action_by_name, u.role AS action_by_role
            FROM complaint_logs cl
            LEFT JOIN users u ON u.id = cl.action_by_user_id
            WHERE cl.complaint_id = ?
            ORDER BY cl.created_at ASC, cl.id ASC
        """, (complaint_id,)).fetchall()

        g.db.execute("""
            INSERT INTO complaint_deletion_audit (
                complaint_id, tracking_id, registration_number, panchayat_id,
                complaint_snapshot, complaint_logs, deleted_by_user_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            complaint['id'], complaint['tracking_id'], complaint['registration_number'],
            complaint['panchayat_id'], json.dumps(dict(complaint), default=str),
            json.dumps([dict(log) for log in complaint_logs], default=str),
            g.user['id']
        ))
        deleted = g.db.execute("DELETE FROM complaints WHERE id = ?", (complaint_id,))
        if deleted.rowcount != 1:
            raise sqlite3.IntegrityError("Complaint deletion affected an unexpected number of rows.")
        g.db.commit()

    except sqlite3.Error as error:
        g.db.rollback()
        app.logger.error(
            "Failed to delete complaint %s (tracking ID %s): %s",
            complaint_id, complaint['tracking_id'], error
        )
        return jsonify({
            'error': 'The complaint could not be deleted because of a database error. No changes were saved.'
        }), 500

    if deleted_citizen:
        queue_email_notification(
            f'complaint:deleted:{complaint_id}', 'ADMIN_COMPLAINT_DELETED', deleted_citizen,
            title=f'Complaint record deleted: {complaint["tracking_id"]}',
            description='An administrator removed this complaint record after recording the action in the administrative audit log.',
            related_type='complaint', related_id=complaint_id,
        )
    notify_administrators(
        f'complaint:deleted:{complaint_id}', 'ADMIN_COMPLAINT_DELETED',
        title=f'Complaint deleted: {complaint["tracking_id"]}',
        description=f'Administrator {g.user["name"]} deleted the complaint after audit logging.',
        related_type='complaint', related_id=complaint_id,
    )

    return jsonify({
        'success': True,
        'message': f"Complaint {complaint['tracking_id']} deleted successfully."
    })

@app.route('/admin/panchayats', methods=['GET', 'POST'])
@role_required('admin')
def admin_panchayats():
    cursor = g.db.cursor()

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        code = request.form.get('code', '').strip().upper()
        block = request.form.get('block', '').strip()
        district = request.form.get('district', '').strip()
        state = 'Karnataka'
        population = request.form.get('population', type=int) or 0
        total_budget = request.form.get('total_budget', type=float) or 0.0
        latitude = request.form.get('latitude', type=float)
        longitude = request.form.get('longitude', type=float)

        cursor.execute("SELECT id FROM panchayats WHERE code = ?", (code,))
        if cursor.fetchone():
            flash(f"A Gram Panchayat with code '{code}' already exists.", "danger")
            return redirect(url_for('admin_panchayats'))

        cursor.execute("""
            INSERT INTO panchayats (name, code, block, district, state, population, total_budget, allocated_budget, spent_budget, latitude, longitude)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?)
        """, (name, code, block, district, state, population, total_budget, total_budget, latitude, longitude))
        g.db.commit()

        flash(f"Gram Panchayat '{name}' registered successfully!", "success")
        return redirect(url_for('admin_panchayats'))

    search_q = request.args.get('q', '').strip()
    page = max(1, request.args.get('page', 1, type=int))
    per_page = 30
    offset = (page - 1) * per_page

    where_clause = ""
    params = []
    if search_q:
        where_clause = "WHERE p.name LIKE ? OR p.code LIKE ? OR p.district LIKE ? OR p.block LIKE ?"
        term = f"%{search_q}%"
        params = [term, term, term, term]

    cursor.execute(f"SELECT COUNT(*) FROM panchayats p {where_clause}", params)
    total_count = cursor.fetchone()[0]
    total_pages = max(1, (total_count + per_page - 1) // per_page)

    cursor.execute(f"""
        SELECT p.*,
               (SELECT COUNT(*) FROM complaints c
                WHERE c.panchayat_id = p.id AND c.status != 'DUPLICATE') as complaint_count,
               (SELECT COUNT(*) FROM users u WHERE u.panchayat_id = p.id AND u.role = 'officer') as officer_count
        FROM panchayats p
        {where_clause}
        ORDER BY p.name ASC
        LIMIT ? OFFSET ?
    """, params + [per_page, offset])
    panchayats = cursor.fetchall()

    return render_template(
        'admin/panchayats.html',
        panchayats=panchayats,
        search_q=search_q,
        page=page,
        total_pages=total_pages,
        total_count=total_count
    )

@app.route('/admin/district-officers', methods=['GET', 'POST'])
@role_required('admin')
def admin_district_officers():
    cursor = g.db.cursor()

    district_rows = cursor.execute(
        'SELECT id, name FROM districts WHERE active = 1 ORDER BY name'
    ).fetchall()
    if not district_rows:
        district_rows = [
            {'id': district_slug(row['district']), 'name': row['district']}
            for row in cursor.execute(
                "SELECT DISTINCT district FROM panchayats WHERE district IS NOT NULL AND TRIM(district) != '' ORDER BY district"
            ).fetchall()
        ]

    if request.method == 'POST':
        action = request.form.get('action', 'create')
        officer_id = request.form.get('officer_id', type=int)

        if action == 'toggle_account_status':
            officer = cursor.execute(
                "SELECT id, name, email, account_status FROM users WHERE id = ? AND role = 'district_officer'",
                (officer_id,),
            ).fetchone()
            if not officer:
                flash('District Officer account not found.', 'danger')
                return redirect(url_for('admin_district_officers'))
            new_status = 'suspended' if officer['account_status'] == 'active' else 'active'
            cursor.execute('UPDATE users SET account_status = ? WHERE id = ?', (new_status, officer_id))
            g.db.commit()
            flash(f"{officer['name']}'s account is now {new_status}.", 'success')
            return redirect(url_for('admin_district_officers'))

        if action == 'reset_password':
            temporary_password = request.form.get('temporary_password', '')
            if len(temporary_password) < 12:
                flash('Temporary passwords must be at least 12 characters long.', 'warning')
                return redirect(url_for('admin_district_officers'))
            officer = cursor.execute(
                "SELECT id, name, email FROM users WHERE id = ? AND role = 'district_officer'",
                (officer_id,),
            ).fetchone()
            if not officer:
                flash('District Officer account not found.', 'danger')
                return redirect(url_for('admin_district_officers'))
            cursor.execute(
                'UPDATE users SET password_hash = ?, account_status = ? WHERE id = ?',
                (generate_password_hash(temporary_password), 'active', officer_id),
            )
            g.db.commit()
            flash('District Officer password reset. Share the temporary password through a secure channel.', 'success')
            return redirect(url_for('admin_district_officers'))

        if action == 'update':
            name = request.form.get('name', '').strip()
            email = request.form.get('email', '').strip().lower()
            phone = request.form.get('phone', '').strip()
            designation = request.form.get('designation', '').strip()
            district_id = request.form.get('district_id', '').strip()
            account_status = request.form.get('account_status', '').strip()
            valid_district = next((row for row in district_rows if row['id'] == district_id), None)
            if not all((officer_id, name, email, phone, designation, valid_district)):
                flash('Name, email, mobile number, designation and district are required.', 'warning')
                return redirect(url_for('admin_district_officers'))
            duplicate = cursor.execute(
                'SELECT id FROM users WHERE LOWER(email) = ? AND id != ?', (email, officer_id)
            ).fetchone()
            if duplicate:
                flash('Another account already uses that email address.', 'danger')
                return redirect(url_for('admin_district_officers'))
            if account_status not in {'active', 'suspended'}:
                account_status = 'active'
            cursor.execute("""
                UPDATE users
                SET name = ?, email = ?, phone = ?, designation = ?, district_id = ?,
                    district_officer_district_id = ?, account_status = ?
                WHERE id = ? AND role = 'district_officer'
            """, (name, email, phone, designation, district_id, district_id, account_status, officer_id))
            g.db.commit()
            flash('District Officer account updated.', 'success')
            return redirect(url_for('admin_district_officers'))

        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        phone = request.form.get('phone', '').strip()
        designation = request.form.get('designation', '').strip()
        district_id = request.form.get('district_id', '').strip()
        account_status = request.form.get('account_status', 'active').strip()
        temporary_password = request.form.get('temporary_password', '')
        valid_district = next((row for row in district_rows if row['id'] == district_id), None)
        if not all((name, email, phone, designation, valid_district)):
            flash('Full name, email, mobile number, designation and district are required.', 'warning')
            return redirect(url_for('admin_district_officers'))
        if len(temporary_password) < 12:
            flash('Temporary passwords must be at least 12 characters long.', 'warning')
            return redirect(url_for('admin_district_officers'))
        if account_status not in {'active', 'suspended'}:
            account_status = 'active'
        if cursor.execute('SELECT id FROM users WHERE LOWER(email) = ?', (email,)).fetchone():
            flash('An account with this email already exists.', 'danger')
            return redirect(url_for('admin_district_officers'))
        cursor.execute("""
            INSERT INTO users (
                name, email, password_hash, role, phone, account_status,
                district_id, district_officer_district_id, designation, email_verified
            ) VALUES (?, ?, ?, 'district_officer', ?, ?, ?, ?, ?, 1)
        """, (
            name, email, generate_password_hash(temporary_password), phone,
            account_status, district_id, district_id, designation,
        ))
        officer_id = cursor.lastrowid
        g.db.commit()
        account = cursor.execute(
            'SELECT id, name, email FROM users WHERE id = ?', (officer_id,)
        ).fetchone()
        queue_email_notification(
            f'account:district-officer-created:{officer_id}', 'DISTRICT_OFFICER_CREATED', account,
            title='Your SmartGram District Officer account was created',
            description='An administrator created your District Officer account. Use the temporary password provided through a secure channel, then complete email OTP verification at Staff Login.',
            related_type='user', related_id=officer_id,
            link=url_for('login_staff', _external=True),
        )
        flash(f'District Officer account for {name} created for {valid_district["name"]}.', 'success')
        return redirect(url_for('admin_district_officers'))

    district_officers = cursor.execute("""
        SELECT u.*, d.name AS district_name
        FROM users u
        LEFT JOIN districts d ON d.id = u.district_id
        WHERE u.role = 'district_officer'
        ORDER BY u.name
    """).fetchall()
    return render_template(
        'admin/district_officers.html',
        district_officers=district_officers,
        districts=district_rows,
    )


@app.route('/admin/officers', methods=['GET', 'POST'])
@role_required('admin')
def admin_officers():
    cursor = g.db.cursor()

    if request.method == 'POST':
        if request.form.get('action') == 'toggle_account_status':
            officer_id = request.form.get('officer_id', type=int)
            officer = cursor.execute(
                "SELECT id, name, email, role, account_status FROM users WHERE id = ? AND role = 'officer'",
                (officer_id,),
            ).fetchone()
            if not officer:
                flash('Officer account not found.', 'danger')
                return redirect(url_for('admin_officers'))
            new_status = 'suspended' if officer['account_status'] == 'active' else 'active'
            cursor.execute('UPDATE users SET account_status = ? WHERE id = ?', (new_status, officer_id))
            g.db.commit()
            event_type = 'OFFICER_SUSPENDED' if new_status == 'suspended' else 'OFFICER_ACTIVATED'
            queue_email_notification(
                f'account:officer-status:{officer_id}:{new_status}:{datetime.now().strftime("%Y%m%d%H%M%S")}',
                event_type, officer, title=f'Officer account {new_status}',
                description=f'Your SmartGram officer account was {new_status} by an administrator.',
                related_type='user', related_id=officer_id,
                link=url_for('login_officer', _external=True),
            )
            flash(f"{officer['name']}'s account is now {new_status}.", 'success')
            return redirect(url_for('admin_officers'))
        if request.form.get('action') == 'toggle_bill_verifier':
            flash('Bill verification authority is restricted to District Officers. This legacy GP Officer setting is no longer used.', 'info')
            return redirect(url_for('admin_officers'))
        if request.form.get('action') == 'toggle_district_officer':
            flash('District Officers are managed as separate accounts. Use District Officer Account Management.', 'info')
            return redirect(url_for('admin_district_officers'))
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        phone = request.form.get('phone', '').strip()
        panchayat_id = request.form.get('panchayat_id', type=int)
        address = request.form.get('address', '').strip()

        cursor.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,))
        if cursor.fetchone():
            flash("An account with this email already exists.", "danger")
            return redirect(url_for('admin_officers'))

        pwd_hash = generate_password_hash(password)
        cursor.execute("""
            INSERT INTO users (name, email, password_hash, role, phone, panchayat_id, address)
            VALUES (?, ?, ?, 'officer', ?, ?, ?)
        """, (name, email, pwd_hash, phone, panchayat_id, address))
        g.db.commit()

        officer_user = g.db.execute('SELECT id, name, email FROM users WHERE LOWER(email) = ?', (email,)).fetchone()
        queue_email_notification(
            f'account:officer-created:{officer_user["id"]}', 'OFFICER_CREATED', officer_user,
            title='Your Gram Panchayat Officer account was created',
            description='An administrator created your SmartGram officer account. Sign in using the credentials provided to you separately.',
            related_type='user', related_id=officer_user['id'], link=url_for('login_officer', _external=True),
        )
        queue_email_notification(
            f'account:officer-assigned:{officer_user["id"]}:{panchayat_id}', 'OFFICER_ASSIGNED', officer_user,
            title='Gram Panchayat assignment',
            description='Your officer account has been assigned to a Gram Panchayat.',
            related_type='user', related_id=officer_user['id'],
            link=url_for('login_officer', _external=True),
        )

        flash(f"Officer '{name}' created and assigned to Gram Panchayat!", "success")
        return redirect(url_for('admin_officers'))

    cursor.execute("""
        SELECT u.*, p.name as panchayat_name, p.district as panchayat_district
        FROM users u
        LEFT JOIN panchayats p ON u.panchayat_id = p.id
        WHERE u.role = 'officer'
        ORDER BY u.name ASC
    """)
    officers = cursor.fetchall()

    return render_template('admin/officers.html', officers=officers)



@app.route('/admin/budget-records')
@role_required('admin')
def admin_budget_records():
    records = g.db.execute("""
        SELECT br.*, p.name AS panchayat_name, u.name AS officer_name
        FROM budget_records br
        JOIN panchayats p ON p.id = br.panchayat_id
        JOIN users u ON u.id = br.created_by_officer_id
        ORDER BY br.updated_at DESC, br.id DESC
    """).fetchall()
    return render_template(
        'admin/officer_records.html',
        record_type='budget',
        records=records,
    )


@app.route('/admin/scheme-records')
@role_required('admin')
def admin_scheme_records():
    schemes = g.db.execute("""
        SELECT gs.*, p.name AS panchayat_name, u.name AS officer_name
        FROM government_schemes gs
        JOIN panchayats p ON p.id = gs.panchayat_id
        JOIN users u ON u.id = gs.created_by_officer_id
        ORDER BY gs.updated_at DESC, gs.id DESC
    """).fetchall()
    return render_template(
        'admin/officer_records.html',
        record_type='scheme',
        schemes=schemes,
    )

@app.route('/admin/projects', methods=['GET', 'POST'])
@role_required('admin')
def admin_projects():
    cursor = g.db.cursor()

    if request.method == 'POST':
        panchayat_id = request.form.get('panchayat_id', type=int)
        project_name = request.form.get('project_name', '').strip()
        category = request.form.get('category', '').strip()
        description = request.form.get('description', '').strip()
        sanctioned_amount = request.form.get('sanctioned_amount', type=float) or 0.0
        contractor_name = request.form.get('contractor_name', '').strip()
        start_date = request.form.get('start_date')
        target_date = request.form.get('target_date')

        cursor.execute("""
            INSERT INTO development_projects (
                panchayat_id, project_name, category, description,
                sanctioned_amount, expenditure_amount, contractor_name,
                start_date, target_date, progress_percent, status
            ) VALUES (?, ?, ?, ?, ?, 0.0, ?, ?, ?, 0, 'Approved')
        """, (panchayat_id, project_name, category, description, sanctioned_amount, contractor_name, start_date, target_date))
        project_id = cursor.lastrowid
        g.db.commit()

        notify_panchayat_citizens(
            f'development-project:{project_id}:created', 'DEVELOPMENT_UPDATE', panchayat_id,
            title=f'Village development update: {project_name}',
            description='A new village development project was sanctioned for your Gram Panchayat.',
            related_type='development_project', related_id=project_id,
            preference='development_updates', link=url_for('public_map', _external=True),
        )

        flash(f"Project '{project_name}' sanctioned successfully!", "success")
        return redirect(url_for('admin_projects'))

    cursor.execute("""
        SELECT dp.*, p.name as panchayat_name
        FROM development_projects dp
        JOIN panchayats p ON dp.panchayat_id = p.id
        ORDER BY dp.id DESC
    """)
    projects = cursor.fetchall()

    return render_template('admin/projects.html', projects=projects)

@app.route('/admin/reports')
@role_required('admin')
def admin_reports():
    cursor = g.db.cursor()

    # Category statistics
    cursor.execute("""
        SELECT category, COUNT(*) as count,
               SUM(CASE WHEN status = 'Resolved' THEN 1 ELSE 0 END) as resolved_count
        FROM complaints
        GROUP BY category
    """)
    category_stats = cursor.fetchall()

    # Panchayat performance
    cursor.execute("""
        SELECT p.name,
               COUNT(c.id) as total_complaints,
               SUM(CASE WHEN c.status = 'Resolved' THEN 1 ELSE 0 END) as resolved_count,
               AVG(c.citizen_rating) as avg_rating
        FROM panchayats p
        LEFT JOIN complaints c ON p.id = c.panchayat_id
        GROUP BY p.id
    """)
    panchayat_stats = cursor.fetchall()

    cursor.execute("""
        SELECT * FROM notification_logs
        WHERE channel = 'Email'
        ORDER BY created_at DESC LIMIT 20
    """)
    notification_logs = cursor.fetchall()

    return render_template(
        'admin/reports.html',
        category_stats=category_stats,
        panchayat_stats=panchayat_stats,
        notification_logs=notification_logs
    )

@app.route('/admin/email')
@role_required('admin')
def admin_email():
    cursor = g.db.cursor()
    stats = cursor.execute("""
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN delivery_status = 'SENT' THEN 1 ELSE 0 END) AS sent,
               SUM(CASE WHEN delivery_status = 'PENDING' THEN 1 ELSE 0 END) AS pending,
               SUM(CASE WHEN delivery_status = 'FAILED' THEN 1 ELSE 0 END) AS failed
        FROM complaint_email_notifications
    """).fetchone()

    search = request.args.get('q', '').strip()
    status_filter = request.args.get('status', '').upper()
    start_date = request.args.get('start_date', '').strip()
    end_date = request.args.get('end_date', '').strip()
    valid_statuses = {'PENDING', 'SENT', 'FAILED'}
    conditions = []
    params = []

    if start_date and end_date and start_date > end_date:
        flash('Start date cannot be later than end date.', 'warning')
        start_date = ''
        end_date = ''
    if status_filter in valid_statuses:
        conditions.append('n.delivery_status = ?')
        params.append(status_filter)
    if start_date:
        try:
            datetime.strptime(start_date, '%Y-%m-%d')
            conditions.append('date(n.created_at) >= date(?)')
            params.append(start_date)
        except ValueError:
            flash('Start date must use YYYY-MM-DD format.', 'warning')
            start_date = ''
    if end_date:
        try:
            datetime.strptime(end_date, '%Y-%m-%d')
            conditions.append('date(n.created_at) <= date(?)')
            params.append(end_date)
        except ValueError:
            flash('End date must use YYYY-MM-DD format.', 'warning')
            end_date = ''
    if search:
        conditions.append('c.tracking_id LIKE ?')
        params.append(f'%{search}%')

    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ''
    total_logs = cursor.execute(f"""
        SELECT COUNT(*)
        FROM complaint_email_notifications n
        JOIN complaints c ON c.id = n.complaint_id
        {where_sql}
    """, params).fetchone()[0]
    page = max(1, request.args.get('page', 1, type=int))
    per_page = 50
    logs = cursor.execute(f"""
        SELECT n.*, c.tracking_id, c.registration_number, c.category,
               c.created_at AS complaint_created_at, p.name AS panchayat_name
        FROM complaint_email_notifications n
        JOIN complaints c ON c.id = n.complaint_id
        JOIN panchayats p ON p.id = c.panchayat_id
        {where_sql}
        ORDER BY n.created_at DESC
        LIMIT ? OFFSET ?
    """, params + [per_page, (page - 1) * per_page]).fetchall()
    return render_template(
        'admin/email.html',
        stats=stats,
        logs=logs,
        search=search,
        status_filter=status_filter,
        start_date=start_date,
        end_date=end_date,
        page=page,
        total_pages=max(1, (total_logs + per_page - 1) // per_page),
        total_logs=total_logs,
    )

@app.route('/admin/email/<int:notification_id>/retry', methods=['POST'])
@role_required('admin')
def admin_retry_email(notification_id):
    notification = g.db.execute("""
        SELECT id, delivery_status FROM complaint_email_notifications
        WHERE id = ? AND notification_type = ?
    """, (notification_id, email_service.COMPLAINT_REGISTERED)).fetchone()
    if not notification:
        abort(404)
    if notification['delivery_status'] == 'SENT':
        flash('This email was submitted successfully and cannot be retried.', 'warning')
        return redirect(url_for('admin_email'))

    result = send_complaint_registration_email(notification_id, force=True)
    if result == 'SENT':
        flash('Email submission accepted by the SMTP server.', 'success')
    elif result == 'PENDING':
        flash('Email remains pending; SMTP is disabled or another attempt is in progress.', 'info')
    else:
        flash('Email submission failed. The complaint remains registered.', 'warning')
    return redirect(url_for('admin_email'))


@app.route('/admin/email/monitor')
@role_required('admin')
def admin_email_monitor():
    stats = g.db.execute("""
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN delivery_status = 'SENT' THEN 1 ELSE 0 END) AS sent,
               SUM(CASE WHEN delivery_status IN ('PENDING', 'SENDING') THEN 1 ELSE 0 END) AS pending,
               SUM(CASE WHEN delivery_status = 'FAILED' THEN 1 ELSE 0 END) AS failed
        FROM email_notifications
    """).fetchone()
    status = request.args.get('status', '').upper()
    if status not in {'PENDING', 'SENDING', 'SENT', 'FAILED'}:
        status = ''
    where = 'WHERE delivery_status = ?' if status else ''
    params = [status] if status else []
    total = g.db.execute(f'SELECT COUNT(*) FROM email_notifications {where}', params).fetchone()[0]
    page = max(request.args.get('page', 1, type=int), 1)
    per_page = 50
    logs = g.db.execute(f"""
        SELECT * FROM email_notifications {where}
        ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?
    """, params + [per_page, (page - 1) * per_page]).fetchall()
    return render_template(
        'admin/email_monitor.html', stats=stats, logs=logs, status_filter=status,
        page=page, total_pages=max(1, (total + per_page - 1) // per_page), total=total,
    )


@app.route('/admin/email/monitor/<int:notification_id>/retry', methods=['POST'])
@role_required('admin')
def admin_retry_central_email(notification_id):
    result = notification_service.attempt_email_delivery(
        g.db, configured_mail_settings(), notification_id, force=True
    )
    flash(
        'Email was accepted by the configured SMTP server.' if result == 'SENT'
        else ('Email remains pending.' if result == 'PENDING' else 'Email retry failed; see the delivery error in the monitor.'),
        'success' if result == 'SENT' else 'warning',
    )
    return redirect(url_for('admin_email_monitor'))


@app.cli.command('init-admin')
def init_admin_command():
    """Create the initial Admin account using hidden terminal password prompts."""
    name = ' '.join(click.prompt('Admin name').split())
    email = click.prompt('Admin email').strip().lower()
    password = click.prompt(
        'Admin password',
        hide_input=True,
        confirmation_prompt=True,
    )

    if not valid_person_name(name):
        raise click.ClickException('Enter a valid Admin name.')
    if not valid_account_email(email):
        raise click.ClickException('Enter a valid email address.')
    if (
        len(password) < 12
        or not re.search(r'[A-Z]', password)
        or not re.search(r'[a-z]', password)
        or not re.search(r'\d', password)
    ):
        raise click.ClickException(
            'Admin password must be at least 12 characters and include uppercase, lowercase, and a number.'
        )

    init_db()
    conn = get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute(
            "SELECT 1 FROM users WHERE role = 'admin' LIMIT 1"
        ).fetchone():
            conn.rollback()
            raise click.ClickException(
                'An Admin account already exists; initialization is only available before the first Admin is created.'
            )
        if conn.execute(
            'SELECT 1 FROM users WHERE LOWER(email) = ? LIMIT 1',
            (email,),
        ).fetchone():
            conn.rollback()
            raise click.ClickException(
                'An account with this email already exists.'
            )

        conn.execute("""
            INSERT INTO users (name, email, password_hash, role, account_status)
            VALUES (?, ?, ?, 'admin', 'active')
        """, (name, email, generate_password_hash(password)))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        raise click.ClickException(
            'The Admin account conflicts with existing account data.'
        ) from None
    finally:
        conn.close()

    click.echo(f'Initial Admin account created for {email}.')


@app.cli.command('send-test-email')
@click.argument('recipient')
def send_test_email_command(recipient):
    """Submit one SMTP test message to the explicitly supplied recipient."""
    settings = configured_mail_settings()
    try:
        email_service.send_test_email(recipient, settings)
    except Exception as error:
        error_message = email_service.smtp_error_message(error)
        app.logger.warning('SMTP test submission failed: %s', error_message)
        raise click.ClickException(
            f'SMTP test failed: {error_message}'
        ) from None
    click.echo('SMTP accepted one test message; recipient delivery is not confirmed.')

@app.cli.command('diagnose-gmail-smtp')
def diagnose_gmail_smtp_command():
    """Check Gmail SMTP configuration, DNS, and TCP connectivity without sending mail."""
    username = Config.MAIL_USERNAME.strip()
    credentials_present = bool(username and Config.MAIL_PASSWORD and Config.MAIL_DEFAULT_SENDER)
    full_username = email_service.valid_email_address(username)
    sender_matches = email_service.gmail_sender_matches_username(
        username, Config.MAIL_DEFAULT_SENDER
    )
    expected_transport = (
        Config.MAIL_SERVER.strip().lower() == 'smtp.gmail.com'
        and Config.MAIL_PORT == 587
        and Config.MAIL_USE_TLS
        and not Config.MAIL_USE_SSL
    )
    configuration_ok = all((
        Config.MAIL_ENABLED,
        credentials_present,
        full_username,
        sender_matches,
        expected_transport,
    ))

    click.echo(f"MAIL_ENABLED: {Config.MAIL_ENABLED}")
    click.echo(f"Gmail SMTP host/port/STARTTLS: {'OK' if expected_transport else 'INVALID'}")
    click.echo(f"SMTP timeout: {Config.MAIL_TIMEOUT} seconds")
    click.echo(f"SMTP credentials present: {'yes' if credentials_present else 'no'}")
    click.echo(f"Username is a full email address: {'yes' if full_username else 'no'}")
    click.echo(f"Default sender matches username: {'yes' if sender_matches else 'no'}")
    try:
        resolved_count = email_service.resolve_gmail_smtp()
    except Exception as error:
        app.logger.warning("Gmail SMTP network diagnostic failed: %s", email_service.smtp_error_message(error))
        click.echo(f"DNS resolution: FAILED — {email_service.smtp_error_message(error)}")
        raise click.ClickException('No test email was sent.')
    click.echo(f"DNS resolution: OK ({resolved_count} address(es))")
    try:
        email_service.check_gmail_smtp_tcp(Config.MAIL_TIMEOUT)
    except Exception as error:
        app.logger.warning("Gmail SMTP network diagnostic failed: %s", email_service.smtp_error_message(error))
        click.echo(f"TCP connectivity to smtp.gmail.com:587: FAILED — {email_service.smtp_error_message(error)}")
        raise click.ClickException('No test email was sent.')
    click.echo("TCP connectivity to smtp.gmail.com:587: OK")
    if not configuration_ok:
        raise click.ClickException(
            'Network access is available, but mail configuration is incomplete or inconsistent. No email was sent.'
        )
    click.echo('Configuration and network checks passed. No email was sent.')

@app.route('/admin/export/complaints')
@role_required('admin')
def export_complaints_csv():
    cursor = g.db.cursor()
    cursor.execute("""
        SELECT c.tracking_id, c.category, c.subcategory, c.title, c.urgency, c.status,
               p.name as panchayat_name, u.name as citizen_name, c.created_at, c.updated_at
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        JOIN users u ON c.citizen_id = u.id
        ORDER BY c.id DESC
    """)
    rows = cursor.fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Tracking ID', 'Category', 'Subcategory', 'Title', 'Urgency', 'Status', 'Gram Panchayat', 'Citizen Name', 'Filed Date', 'Last Updated'])

    for r in rows:
        writer.writerow([r['tracking_id'], r['category'], r['subcategory'], r['title'], r['urgency'], r['status'], r['panchayat_name'], r['citizen_name'], r['created_at'], r['updated_at']])

    output.seek(0)
    return send_file(
        io.BytesIO(output.getvalue().encode('utf-8-sig')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f"SmartGram_Complaints_{datetime.now().strftime('%Y%m%d')}.csv"
    )

# -------------------------------------------------------------
# Admin Citizen Management
# -------------------------------------------------------------
@app.route('/admin/citizens')
@role_required('admin')
def admin_citizens():
    cursor = g.db.cursor()
    search_q = request.args.get('q', '').strip()
    panchayat_filter = request.args.get('panchayat_id', type=int)
    page = max(1, request.args.get('page', 1, type=int))
    per_page = 30
    offset = (page - 1) * per_page

    where_clauses = ["u.role = 'citizen'"]
    params = []

    if search_q:
        where_clauses.append("(u.name LIKE ? OR u.email LIKE ? OR u.phone LIKE ? OR p.name LIKE ?)")
        term = f"%{search_q}%"
        params.extend([term, term, term, term])

    if panchayat_filter:
        where_clauses.append("u.panchayat_id = ?")
        params.append(panchayat_filter)

    where_sql = " WHERE " + " AND ".join(where_clauses)

    count_query = f"""
        SELECT COUNT(*)
        FROM users u
        LEFT JOIN panchayats p ON u.panchayat_id = p.id
        {where_sql}
    """
    cursor.execute(count_query, params)
    total_citizens = cursor.fetchone()[0]
    total_pages = max(1, (total_citizens + per_page - 1) // per_page)

    query = f"""
        SELECT u.*, p.name as panchayat_name, p.district as panchayat_district,
               (SELECT COUNT(*) FROM complaints c WHERE c.citizen_id = u.id) as complaint_count
        FROM users u
        LEFT JOIN panchayats p ON u.panchayat_id = p.id
        {where_sql}
        ORDER BY u.created_at DESC
        LIMIT ? OFFSET ?
    """
    cursor.execute(query, params + [per_page, offset])
    citizens = cursor.fetchall()

    # KPI counts
    cursor.execute("SELECT COUNT(*) FROM users WHERE role = 'citizen'")
    kpi_total = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM complaints")
    kpi_complaints = cursor.fetchone()[0]

    return render_template(
        'admin/citizens.html',
        citizens=citizens,
        search_q=search_q,
        panchayat_filter=panchayat_filter,
        page=page,
        total_pages=total_pages,
        total_citizens=total_citizens,
        kpi_total=kpi_total,
        kpi_complaints=kpi_complaints
    )

# -------------------------------------------------------------
# Common In-App Notifications Drawer
# -------------------------------------------------------------
@app.route('/notifications')
@login_required
def view_notifications():
    cursor = g.db.cursor()
    user_notifications = cursor.execute("""
        SELECT * FROM notifications
        WHERE user_id = ?
        ORDER BY is_read ASC, created_at DESC, id DESC
    """, (g.user['id'],)).fetchall()
    unread_total = sum(1 for n in user_notifications if not n['is_read'])
    return render_template(
        'notifications.html',
        notifications=user_notifications,
        unread_total=unread_total,
    )


@app.route('/notifications/<int:notification_id>/open')
@login_required
def open_notification(notification_id):
    notif = g.db.execute(
        'SELECT id, link FROM notifications WHERE id = ? AND user_id = ?',
        (notification_id, g.user['id']),
    ).fetchone()
    if not notif:
        abort(404)
    g.db.execute(
        'UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?',
        (notification_id, g.user['id']),
    )
    g.db.commit()
    target = safe_next_url(notif['link'])
    if target:
        return redirect(target)
    return redirect(dashboard_url_for_role(g.user['role']))


@app.route('/notifications/<int:notification_id>/read', methods=['POST'])
@login_required
def mark_notification_read(notification_id):
    updated = g.db.execute(
        'UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?',
        (notification_id, g.user['id']),
    ).rowcount
    g.db.commit()
    if not updated:
        abort(404)
    if request.headers.get('Accept') == 'application/json':
        return jsonify({'status': 'ok'})
    ref = safe_next_url(request.form.get('next'))
    return redirect(ref or url_for('view_notifications'))


@app.route('/notifications/mark-all-read', methods=['POST'])
@login_required
def mark_all_notifications_read():
    g.db.execute(
        'UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0',
        (g.user['id'],),
    )
    g.db.commit()
    if request.headers.get('Accept') == 'application/json':
        return jsonify({'status': 'ok'})
    ref = safe_next_url(request.form.get('next'))
    return redirect(ref or url_for('view_notifications'))


@app.route('/api/notifications/summary')
@login_required
def notifications_summary_api():
    unread_count = g.db.execute(
        'SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0',
        (g.user['id'],),
    ).fetchone()[0]
    rows = g.db.execute("""
        SELECT id, title, message, link, is_read, notification_type, created_at
        FROM notifications
        WHERE user_id = ?
        ORDER BY is_read ASC, created_at DESC, id DESC
        LIMIT 6
    """, (g.user['id'],)).fetchall()
    return jsonify({
        'unread_count': unread_count,
        'notifications': [dict(row) for row in rows],
    })


@app.route('/account/notifications', methods=['GET', 'POST'])
@role_required(['citizen', 'officer'])
def email_notification_preferences():
    if request.method == 'POST':
        g.db.execute("""
            INSERT INTO email_notification_preferences (user_id, scheme_updates, budget_updates, development_updates)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                scheme_updates = excluded.scheme_updates,
                budget_updates = excluded.budget_updates,
                development_updates = excluded.development_updates,
                updated_at = CURRENT_TIMESTAMP
        """, (g.user['id'], int(request.form.get('scheme_updates') == 'on'),
              int(request.form.get('budget_updates') == 'on'),
              int(request.form.get('development_updates') == 'on')))
        g.db.commit()
        flash('Optional email notification preferences were saved. Essential account and complaint emails remain enabled.', 'success')
        return redirect(url_for('email_notification_preferences'))
    preferences = g.db.execute(
        'SELECT * FROM email_notification_preferences WHERE user_id = ?', (g.user['id'],)
    ).fetchone()
    defaults = {'scheme_updates': 0, 'budget_updates': 0, 'development_updates': 0}
    return render_template('account/email_preferences.html', preferences=preferences or defaults)

@app.route('/api/offline/bootstrap')
def offline_bootstrap():
    denied = offline_authorization(('citizen', 'officer'))
    if denied:
        return denied
    if g.user['panchayat_id'] is None:
        return offline_json({'error': 'Your account is not assigned to a Gram Panchayat.'}, 403)

    cursor = g.db.cursor()
    cursor.execute("SELECT id, name FROM panchayats WHERE id = ?", (g.user['panchayat_id'],))
    panchayat = cursor.fetchone()
    if not panchayat:
        return offline_json({'error': 'Your Gram Panchayat assignment is unavailable.'}, 403)

    assigned_complaints = []
    if g.user['role'] == 'officer':
        cursor.execute("""
            SELECT id, tracking_id, category, subcategory, title, description,
                   location_address, latitude, longitude, status, urgency,
                   officer_action_notes, resolution_notes, updated_at, assigned_officer_id
            FROM complaints
            WHERE panchayat_id = ? AND assigned_officer_id = ?
              AND status IN ('Pending', 'Assigned', 'In Progress')
            ORDER BY CASE urgency WHEN 'Critical' THEN 1 WHEN 'High' THEN 2
                                  WHEN 'Medium' THEN 3 ELSE 4 END, created_at DESC
            LIMIT 200
        """, (panchayat['id'], g.user['id']))
        for row in cursor.fetchall():
            complaint = dict(row)
            complaint['offline_version'] = complaint_offline_version(row)
            assigned_complaints.append(complaint)

    return offline_json({
        'identity': {
            'user_id': g.user['id'],
            'role': g.user['role'],
            'panchayat_id': panchayat['id'],
            'panchayat_name': panchayat['name']
        },
        'csrf_token': generate_csrf_token(),
        'categories': {
            category: sorted(subcategories)
            for category, subcategories in OFFLINE_SUBCATEGORIES.items()
        },
        'assigned_complaints': assigned_complaints
    })

@app.route('/api/offline/sync-status')
def offline_sync_status():
    denied = offline_authorization(('citizen', 'officer'))
    if denied:
        return denied

    cursor = g.db.cursor()
    cursor.execute("""
        SELECT record_type, COUNT(*) AS count
        FROM offline_sync_records
        WHERE user_id = ? AND panchayat_id = ?
        GROUP BY record_type
    """, (g.user['id'], g.user['panchayat_id']))
    records = {row['record_type']: row['count'] for row in cursor.fetchall()}
    cursor.execute("""
        SELECT COUNT(*) FROM complaint_attachments
        WHERE user_id = ? AND panchayat_id = ?
    """, (g.user['id'], g.user['panchayat_id']))
    attachment_count = cursor.fetchone()[0]
    cursor.execute("""
        SELECT MAX(synced_at) FROM offline_sync_records
        WHERE user_id = ? AND panchayat_id = ?
    """, (g.user['id'], g.user['panchayat_id']))
    last_sync = cursor.fetchone()[0]
    return offline_json({
        'synced_complaints': records.get('complaint', 0),
        'synced_actions': records.get('action', 0),
        'uploaded_attachments': attachment_count,
        'last_successful_sync': last_sync
    })

@app.route('/api/offline/pending')
def offline_pending():
    denied = offline_authorization(('citizen', 'officer'))
    if denied:
        return denied

    client_uuids = request.args.getlist('client_uuid')
    if len(client_uuids) > 100:
        return offline_json({'error': 'Request no more than 100 client IDs at a time.'}, 400)
    if not client_uuids:
        return offline_json({'records': []})

    canonical_uuids = [offline_uuid(value) for value in client_uuids]
    if any(value is None for value in canonical_uuids):
        return offline_json({'error': 'A client ID is not a valid UUID.'}, 400)

    placeholders = ','.join('?' for _ in canonical_uuids)
    cursor = g.db.cursor()
    cursor.execute(f"""
        SELECT sync.client_uuid, sync.record_type, sync.complaint_id,
               complaint.tracking_id
        FROM offline_sync_records AS sync
        JOIN complaints AS complaint ON complaint.id = sync.complaint_id
        WHERE sync.user_id = ? AND sync.panchayat_id = ?
          AND sync.client_uuid IN ({placeholders})
    """, [g.user['id'], g.user['panchayat_id'], *canonical_uuids])
    return offline_json({'records': [dict(row) for row in cursor.fetchall()]})

@app.route('/api/offline/sync', methods=['POST'])
def offline_sync_complaint():
    denied = offline_authorization(('citizen',))
    if denied:
        return denied
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return offline_json({'error': 'A JSON complaint record is required.'}, 400)
    if not offline_request_identity_matches(payload):
        return offline_json({'error': 'The saved account or Panchayat does not match your current session.'}, 403)

    client_uuid = offline_uuid(payload.get('client_uuid'))
    created_at = offline_created_at(payload.get('created_at'))
    category = payload.get('category')
    subcategory = payload.get('subcategory')
    title = payload.get('title')
    description = payload.get('description')
    location_address = payload.get('location_address', '')
    if not client_uuid or not created_at:
        return offline_json({'error': 'A valid client UUID and creation timestamp are required.'}, 400)
    if (
        not isinstance(category, str)
        or category not in OFFLINE_SUBCATEGORIES
        or not isinstance(subcategory, str)
        or subcategory not in OFFLINE_SUBCATEGORIES[category]
    ):
        return offline_json({'error': 'Select a valid complaint category and subcategory.'}, 400)
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
        return offline_json({'error': 'Complaint title is required and must be at most 200 characters.'}, 400)
    if not isinstance(description, str) or not description.strip() or len(description.strip()) > 5000:
        return offline_json({'error': 'Complaint description is required and must be at most 5000 characters.'}, 400)
    if not isinstance(location_address, str) or len(location_address.strip()) > 300:
        return offline_json({'error': 'Location must be at most 300 characters.'}, 400)
    try:
        latitude = parse_offline_coordinate(payload.get('latitude'), -90, 90)
        longitude = parse_offline_coordinate(payload.get('longitude'), -180, 180)
    except ValueError as error:
        return offline_json({'error': str(error)}, 400)
    if (latitude is None) != (longitude is None):
        return offline_json({'error': 'Latitude and longitude must both be provided or both be empty.'}, 400)

    normalized = {
        'client_uuid': client_uuid,
        'user_id': g.user['id'],
        'panchayat_id': g.user['panchayat_id'],
        'record_type': 'complaint',
        'created_at': created_at,
        'category': category,
        'subcategory': subcategory,
        'title': title.strip(),
        'description': description.strip(),
        'location_address': location_address.strip(),
        'latitude': latitude,
        'longitude': longitude
    }
    payload_hash = offline_payload_hash(normalized)
    ai_result = classify_complaint_ai(
        normalized['title'],
        normalized['description'],
        normalized['category'],
        use_external=False
    )
    cursor = g.db.cursor()
    g.db.execute('BEGIN IMMEDIATE')
    cursor.execute("""
        SELECT sync.user_id, sync.panchayat_id, sync.record_type, sync.payload_hash,
               sync.complaint_id, complaint.tracking_id, complaint.registration_number,
               (SELECT delivery_status FROM complaint_email_notifications
                WHERE complaint_id = complaint.id AND notification_type = ?) AS email_status
        FROM offline_sync_records AS sync
        JOIN complaints AS complaint ON complaint.id = sync.complaint_id
        WHERE sync.client_uuid = ?
    """, (email_service.COMPLAINT_REGISTERED, client_uuid))
    existing = cursor.fetchone()
    if existing:
        g.db.commit()
        if (
            existing['user_id'] == g.user['id']
            and existing['panchayat_id'] == g.user['panchayat_id']
            and existing['record_type'] == 'complaint'
            and existing['payload_hash'] == payload_hash
        ):
            return offline_json({
                'client_uuid': client_uuid,
                'complaint_id': existing['complaint_id'],
                'tracking_id': existing['tracking_id'],
                'registration_number': existing['registration_number'],
                'email_status': existing['email_status'],
                'status': 'synced',
                'duplicate': True,
                'confirmation': 'This complaint was already synchronized.'
            })
        return offline_json({'error': 'This client ID has already been used.'}, 409)

    cursor.execute(
        "SELECT id FROM users WHERE role = 'officer' AND panchayat_id = ? ORDER BY id LIMIT 1",
        (g.user['panchayat_id'],)
    )
    assigned_officer = cursor.fetchone()
    assigned_officer_id = assigned_officer['id'] if assigned_officer else None
    status = 'Assigned' if assigned_officer_id else 'Pending'
    try:
        tracking_id, registration_number = next_complaint_identifiers(cursor, g.user['panchayat_id'])
    except ValueError:
        g.db.rollback()
        return offline_json({'error': 'The assigned Gram Panchayat has no valid district.'}, 400)

    cursor.execute("""
        INSERT INTO complaints (
            tracking_id, citizen_id, panchayat_id, category, subcategory, title, description,
            status, urgency, ai_predicted_category, ai_confidence, ai_priority_score,
            ai_summary, location_address, latitude, longitude, assigned_officer_id,
            registration_number
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        tracking_id, g.user['id'], g.user['panchayat_id'], category, subcategory,
        normalized['title'], normalized['description'], status, ai_result['urgency'],
        ai_result['category'], ai_result['confidence'], ai_result['priority_score'],
        ai_result['summary'], normalized['location_address'], latitude, longitude,
        assigned_officer_id, registration_number
    ))
    complaint_id = cursor.lastrowid
    cursor.execute("""
        INSERT INTO complaint_logs (complaint_id, action_by_user_id, old_status, new_status, notes)
        VALUES (?, ?, NULL, ?, ?)
    """, (
        complaint_id, g.user['id'], status,
        f"Complaint submitted offline and synchronized from SmartGram. Client record: {client_uuid}."
    ))
    cursor.execute("""
        INSERT INTO offline_sync_records (
            client_uuid, user_id, panchayat_id, record_type, complaint_id,
            payload_hash, client_created_at
        ) VALUES (?, ?, ?, 'complaint', ?, ?, ?)
    """, (
        client_uuid, g.user['id'], g.user['panchayat_id'], complaint_id,
        payload_hash, created_at
    ))
    email_notification_id = email_service.create_complaint_notification(
        cursor, complaint_id, g.user['id'], g.user['email']
    )
    g.db.commit()

    email_status = send_complaint_registration_email(email_notification_id)
    notification_service.notify_complaint_submission(
        citizen_user=g.user,
        complaint_id=complaint_id,
        tracking_id=tracking_id,
        panchayat_id=g.user['panchayat_id'],
        category=category,
        title=normalized['title']
    )
    return offline_json({
        'client_uuid': client_uuid,
        'complaint_id': complaint_id,
        'tracking_id': tracking_id,
        'registration_number': registration_number,
        'email_status': email_status,
        'status': 'synced',
        'duplicate': False,
        'confirmation': f'Complaint synchronized. Tracking ID: {tracking_id}. Registration Number: {registration_number}.'
    }, 201)

@app.route('/api/offline/sync-action', methods=['POST'])
def offline_sync_action():
    denied = offline_authorization(('officer',))
    if denied:
        return denied
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return offline_json({'error': 'A JSON officer action is required.'}, 400)
    if not offline_request_identity_matches(payload):
        return offline_json({'error': 'The saved account or Panchayat does not match your current session.'}, 403)

    client_uuid = offline_uuid(payload.get('client_uuid'))
    created_at = offline_created_at(payload.get('created_at'))
    complaint_id = payload.get('server_record_id')
    base_version = payload.get('base_version')
    requested_status = payload.get('status')
    notes = payload.get('notes', '')
    resolution_notes = payload.get('resolution_notes', '')
    if not client_uuid or not created_at or type(complaint_id) is not int or complaint_id < 1:
        return offline_json({'error': 'Valid action, complaint, and creation IDs are required.'}, 400)
    if not isinstance(base_version, str) or len(base_version) != 64:
        return offline_json({'error': 'The action is missing its server version.'}, 400)
    if requested_status is not None and (
        not isinstance(requested_status, str)
        or requested_status not in OFFLINE_STATUS_TRANSITIONS
    ):
        return offline_json({'error': 'Select a valid complaint status.'}, 400)
    if not isinstance(notes, str) or len(notes.strip()) > 2000:
        return offline_json({'error': 'Inspection notes must be at most 2000 characters.'}, 400)
    if not isinstance(resolution_notes, str) or len(resolution_notes.strip()) > 2000:
        return offline_json({'error': 'Resolution notes must be at most 2000 characters.'}, 400)
    notes = notes.strip()
    resolution_notes = resolution_notes.strip()
    if requested_status is None and not notes:
        return offline_json({'error': 'Add inspection notes or a status update.'}, 400)

    normalized = {
        'client_uuid': client_uuid,
        'user_id': g.user['id'],
        'panchayat_id': g.user['panchayat_id'],
        'record_type': 'action',
        'created_at': created_at,
        'complaint_id': complaint_id,
        'base_version': base_version,
        'status': requested_status,
        'notes': notes,
        'resolution_notes': resolution_notes
    }
    payload_hash = offline_payload_hash(normalized)
    cursor = g.db.cursor()
    g.db.execute('BEGIN IMMEDIATE')
    cursor.execute("""
        SELECT user_id, panchayat_id, record_type, payload_hash, complaint_id
        FROM offline_sync_records
        WHERE client_uuid = ?
    """, (client_uuid,))
    existing = cursor.fetchone()
    if existing:
        g.db.commit()
        if (
            existing['user_id'] == g.user['id']
            and existing['panchayat_id'] == g.user['panchayat_id']
            and existing['record_type'] == 'action'
            and existing['payload_hash'] == payload_hash
        ):
            return offline_json({
                'client_uuid': client_uuid,
                'server_record_id': existing['complaint_id'],
                'status': 'synced',
                'duplicate': True,
                'confirmation': 'This officer action was already synchronized.'
            })
        return offline_json({'error': 'This client ID has already been used.'}, 409)

    cursor.execute("""
        SELECT id, tracking_id, status, urgency, officer_action_notes, resolution_notes,
               updated_at, assigned_officer_id, citizen_id
        FROM complaints
        WHERE id = ? AND panchayat_id = ? AND assigned_officer_id = ?
          AND status != 'DUPLICATE'
    """, (complaint_id, g.user['panchayat_id'], g.user['id']))
    complaint = cursor.fetchone()
    if not complaint:
        g.db.rollback()
        return offline_json({'error': 'Complaint is no longer assigned to you or is outside your Panchayat.'}, 404)

    current_version = complaint_offline_version(complaint)
    if current_version != base_version:
        g.db.rollback()
        return offline_json({
            'error': 'The complaint changed on the server after it was downloaded.',
            'conflict': True,
            'current': {
                'server_record_id': complaint['id'],
                'tracking_id': complaint['tracking_id'],
                'status': complaint['status'],
                'urgency': complaint['urgency'],
                'officer_action_notes': complaint['officer_action_notes'],
                'resolution_notes': complaint['resolution_notes'],
                'updated_at': complaint['updated_at'],
                'offline_version': current_version
            }
        }, 409)

    new_status = requested_status or complaint['status']
    if new_status != complaint['status'] and new_status not in OFFLINE_STATUS_TRANSITIONS[complaint['status']]:
        g.db.rollback()
        return offline_json({
            'error': f"Status cannot move from {complaint['status']} to {new_status} while offline."
        }, 400)
    if new_status == 'Resolved' and not resolution_notes:
        g.db.rollback()
        return offline_json({'error': 'A resolution report is required before resolving this complaint.'}, 400)
    updated_notes = complaint['officer_action_notes'] or ''
    if notes:
        timestamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
        entry = f"[Offline {timestamp}] {notes}"
        updated_notes = f"{updated_notes}\n{entry}".strip()
    updated_at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    updated_resolution = resolution_notes if new_status == 'Resolved' else complaint['resolution_notes']
    cursor.execute("""
        UPDATE complaints
        SET status = ?, officer_action_notes = ?, resolution_notes = ?, updated_at = ?
        WHERE id = ? AND panchayat_id = ? AND assigned_officer_id = ?
    """, (
        new_status, updated_notes, updated_resolution, updated_at, complaint_id,
        g.user['panchayat_id'], g.user['id']
    ))
    cursor.execute("""
        INSERT INTO complaint_logs (complaint_id, action_by_user_id, old_status, new_status, notes)
        VALUES (?, ?, ?, ?, ?)
    """, (
        complaint_id, g.user['id'], complaint['status'], new_status,
        notes or resolution_notes or f"Status updated to {new_status} offline."
    ))
    cursor.execute("""
        INSERT INTO offline_sync_records (
            client_uuid, user_id, panchayat_id, record_type, complaint_id,
            payload_hash, client_created_at
        ) VALUES (?, ?, ?, 'action', ?, ?, ?)
    """, (
        client_uuid, g.user['id'], g.user['panchayat_id'], complaint_id,
        payload_hash, created_at
    ))
    cursor.execute("""
        SELECT id, tracking_id, status, urgency, officer_action_notes,
               resolution_notes, updated_at, assigned_officer_id
        FROM complaints WHERE id = ?
    """, (complaint_id,))
    updated_complaint = cursor.fetchone()
    new_version = complaint_offline_version(updated_complaint)
    g.db.commit()

    if new_status != complaint['status']:
        notification_service.notify_status_update(complaint, new_status, notes or resolution_notes)
    return offline_json({
        'client_uuid': client_uuid,
        'server_record_id': complaint_id,
        'tracking_id': complaint['tracking_id'],
        'status_value': new_status,
        'status': 'synced',
        'duplicate': False,
        'offline_version': new_version,
        'confirmation': 'Officer action synchronized.'
    }, 201)

@app.route('/api/offline/complaint/<int:complaint_id>/attachments', methods=['POST'])
def offline_upload_attachment(complaint_id):
    denied = offline_authorization(('citizen',))
    if denied:
        return denied
    try:
        form_user_id = int(request.form.get('user_id', ''))
        form_panchayat_id = int(request.form.get('panchayat_id', ''))
    except ValueError:
        return offline_json({'error': 'Saved account and Panchayat references are required.'}, 400)
    if form_user_id != g.user['id'] or form_panchayat_id != g.user['panchayat_id']:
        return offline_json({'error': 'The saved account or Panchayat does not match your current session.'}, 403)

    client_uuid = offline_uuid(request.form.get('client_uuid'))
    uploaded_file = request.files.get('file')
    if not client_uuid or not uploaded_file or not uploaded_file.filename:
        return offline_json({'error': 'A valid attachment ID and photo are required.'}, 400)
    content = uploaded_file.stream.read(Config.OFFLINE_MAX_PHOTO_BYTES + 1)
    if not content or len(content) > Config.OFFLINE_MAX_PHOTO_BYTES:
        return offline_json({'error': 'Each offline photo must be between 1 byte and 10 MB.'}, 413)
    content_type, extension = detect_offline_image(content)
    if not content_type:
        return offline_json({'error': 'Only valid JPEG, PNG, and WebP image files are accepted.'}, 415)
    if uploaded_file.mimetype not in (content_type, 'application/octet-stream'):
        return offline_json({'error': 'The photo MIME type does not match its file contents.'}, 415)
    content_hash = hashlib.sha256(content).hexdigest()

    cursor = g.db.cursor()
    transaction_active = False
    temporary_path = None
    stored_path = None
    committed = False
    try:
        g.db.execute('BEGIN IMMEDIATE')
        transaction_active = True
        cursor.execute("""
            SELECT id, complaint_id, user_id, panchayat_id, sha256
            FROM complaint_attachments WHERE client_uuid = ?
        """, (client_uuid,))
        existing = cursor.fetchone()
        if existing:
            g.db.commit()
            transaction_active = False
            if (
                existing['complaint_id'] == complaint_id
                and existing['user_id'] == g.user['id']
                and existing['panchayat_id'] == g.user['panchayat_id']
                and existing['sha256'] == content_hash
            ):
                return offline_json({
                    'client_uuid': client_uuid,
                    'attachment_id': existing['id'],
                    'complaint_id': complaint_id,
                    'status': 'synced',
                    'duplicate': True,
                    'url': url_for(
                        'complaint_attachment',
                        complaint_id=complaint_id,
                        attachment_id=existing['id']
                    )
                })
            return offline_json({'error': 'This attachment ID has already been used.'}, 409)

        cursor.execute("""
            SELECT id FROM complaints
            WHERE id = ? AND citizen_id = ? AND panchayat_id = ?
        """, (complaint_id, g.user['id'], g.user['panchayat_id']))
        if not cursor.fetchone():
            g.db.rollback()
            transaction_active = False
            return offline_json({'error': 'Complaint not found for this citizen and Panchayat.'}, 404)

        safe_filename = secure_filename(f"{uuid.uuid4().hex}{extension}")
        temporary_file = tempfile.NamedTemporaryFile(
            mode='wb',
            prefix='.smartgram-upload-',
            suffix='.tmp',
            dir=app.config['UPLOAD_FOLDER'],
            delete=False
        )
        temporary_path = temporary_file.name
        with temporary_file:
            temporary_file.write(content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        stored_path = os.path.join(app.config['UPLOAD_FOLDER'], safe_filename)
        os.replace(temporary_path, stored_path)
        temporary_path = None

        cursor.execute("""
            INSERT INTO complaint_attachments (
                client_uuid, complaint_id, user_id, panchayat_id, stored_filename,
                content_type, file_size, sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            client_uuid, complaint_id, g.user['id'], g.user['panchayat_id'],
            safe_filename, content_type, len(content), content_hash
        ))
        attachment_id = cursor.lastrowid
        g.db.commit()
        transaction_active = False
        committed = True
    finally:
        if transaction_active:
            g.db.rollback()
        if temporary_path:
            cleanup_upload(temporary_path)
        if not committed:
            cleanup_upload(stored_path)

    return offline_json({
        'client_uuid': client_uuid,
        'attachment_id': attachment_id,
        'complaint_id': complaint_id,
        'status': 'synced',
        'duplicate': False,
        'url': url_for(
            'complaint_attachment',
            complaint_id=complaint_id,
            attachment_id=attachment_id
        )
    }, 201)

@app.route('/complaint/<int:complaint_id>/attachments/<int:attachment_id>')
@login_required
def complaint_attachment(complaint_id, attachment_id):
    cursor = g.db.cursor()
    cursor.execute("""
        SELECT attachment.stored_filename, attachment.content_type,
               complaint.citizen_id, complaint.panchayat_id
        FROM complaint_attachments AS attachment
        JOIN complaints AS complaint ON complaint.id = attachment.complaint_id
        WHERE attachment.id = ? AND complaint.id = ?
    """, (attachment_id, complaint_id))
    attachment = cursor.fetchone()
    if not attachment:
        abort(404)
    if g.user['role'] == 'citizen' and attachment['citizen_id'] != g.user['id']:
        abort(404)
    if g.user['role'] == 'officer' and attachment['panchayat_id'] != g.user['panchayat_id']:
        abort(404)

    path = os.path.join(app.config['UPLOAD_FOLDER'], attachment['stored_filename'])
    if not os.path.isfile(path):
        abort(404)
    response = send_file(path, mimetype=attachment['content_type'], conditional=False)
    response.headers['Cache-Control'] = 'no-store, private, max-age=0'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.route('/complaint/<int:complaint_id>/evidence/<int:evidence_id>')
@login_required
def complaint_evidence_file(complaint_id, evidence_id):
    evidence = g.db.execute("""
        SELECT ev.stored_filename, ev.original_filename, ev.content_type,
               c.citizen_id, c.panchayat_id
        FROM complaint_evidence AS ev
        JOIN complaints AS c ON c.id = ev.complaint_id
        WHERE ev.id = ? AND c.id = ?
    """, (evidence_id, complaint_id)).fetchone()
    if not evidence:
        abort(404)
    if g.user['role'] == 'citizen' and evidence['citizen_id'] != g.user['id']:
        abort(404)
    elif g.user['role'] == 'officer' and evidence['panchayat_id'] != g.user['panchayat_id']:
        abort(404)
    elif g.user['role'] not in {'citizen', 'officer', 'admin'}:
        abort(404)

    path = os.path.join(app.config['UPLOAD_FOLDER'], evidence['stored_filename'])
    if not os.path.isfile(path):
        abort(404)

    download = request.args.get('download') == '1'
    response = send_file(
        path,
        mimetype=evidence['content_type'],
        as_attachment=download,
        download_name=evidence['original_filename'] if download else None,
        conditional=True,
    )
    response.headers['Cache-Control'] = 'no-store, private, max-age=0'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

# -------------------------------------------------------------
# AJAX & REST APIs
# -------------------------------------------------------------
@app.route('/api/classify', methods=['POST'])
def api_classify():
    data = request.get_json() or {}
    title = data.get('title', '').strip()
    description = data.get('description', '').strip()
    selected_category = data.get('category', None)

    if not title and not description:
        return jsonify({'error': 'Title or description required'}), 400

    result = classify_complaint_ai(title, description, selected_category)
    return jsonify(result)

@app.route('/api/complaints/geojson')
def api_complaints_geojson():
    panchayat_id = request.args.get('panchayat_id', type=int)
    category = request.args.get('category', '')
    status = request.args.get('status', '')

    cursor = g.db.cursor()
    query = """
        SELECT c.id, c.tracking_id, c.title, c.category, c.subcategory, c.status,
               c.urgency, c.latitude, c.longitude, c.location_address, p.name as panchayat_name
        FROM complaints c
        JOIN panchayats p ON c.panchayat_id = p.id
        WHERE c.status != 'DUPLICATE'
          AND c.latitude IS NOT NULL AND c.longitude IS NOT NULL
    """
    params = []
    if panchayat_id:
        query += " AND c.panchayat_id = ?"
        params.append(panchayat_id)
    if category:
        query += " AND c.category = ?"
        params.append(category)
    if status:
        query += " AND c.status = ?"
        params.append(status)

    cursor.execute(query, params)
    rows = cursor.fetchall()

    features = []
    for r in rows:
        features.append({
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [r['longitude'], r['latitude']]
            },
            "properties": {
                "id": r['id'],
                "tracking_id": r['tracking_id'],
                "title": r['title'],
                "category": r['category'],
                "subcategory": r['subcategory'],
                "status": r['status'],
                "urgency": r['urgency'],
                "location_address": r['location_address'] or '',
                "panchayat_name": r['panchayat_name'],
                "url": url_for('view_complaint', complaint_id=r['id'])
            }
        })

    return jsonify({
        "type": "FeatureCollection",
        "features": features
    })




if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=5000,
        debug=True
    )
