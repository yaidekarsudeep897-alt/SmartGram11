import json
import os

from flask import g, has_request_context, session

SUPPORTED_LANGUAGES = ('en', 'kn')
_TRANSLATIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'translations')


def _load_translations():
    loaded = {}
    for lang in SUPPORTED_LANGUAGES:
        path = os.path.join(_TRANSLATIONS_DIR, f'{lang}.json')
        with open(path, encoding='utf-8') as f:
            loaded[lang] = json.load(f)
    return loaded


TRANSLATIONS = _load_translations()


def normalize_language(lang):
    value = str(lang or '').strip().lower()
    return value if value in SUPPORTED_LANGUAGES else 'en'


def get_current_language():
    if not has_request_context():
        return 'en'
    if getattr(g, 'lang', None) in SUPPORTED_LANGUAGES:
        return g.lang
    if getattr(g, 'user', None) and 'preferred_language' in g.user.keys():
        user_lang = normalize_language(g.user['preferred_language'])
        if user_lang in SUPPORTED_LANGUAGES:
            return user_lang
    if session.get('lang') in SUPPORTED_LANGUAGES:
        return session['lang']
    return 'en'


def t(key, lang=None, **kwargs):
    active_lang = normalize_language(lang) if lang is not None else get_current_language()
    text = TRANSLATIONS.get(active_lang, {}).get(key)
    if text is None:
        text = TRANSLATIONS.get('en', {}).get(key, key)
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, ValueError):
            return text
    return text


def build_phrase_catalog():
    """Return bidirectional phrase pairs plus key maps for instant client-side translation."""
    en_map = TRANSLATIONS.get('en', {})
    kn_map = TRANSLATIONS.get('kn', {})
    en_to_kn = {}
    kn_to_en = {}
    for key, en_val in en_map.items():
        kn_val = kn_map.get(key)
        if en_val and kn_val:
            en_to_kn[en_val] = kn_val
            kn_to_en[kn_val] = en_val

    # Extra high-frequency UI phrases across dashboards, tables, and forms
    extra_pairs = {
        # Navigation & Branding
        'Home': 'ಮುಖಪುಟ',
        'Problem Map': 'ಸಮಸ್ಯೆ ನಕ್ಷೆ',
        'Budget Transparency': 'ಸಾರ್ವಜನಿಕ ಬಜೆಟ್',
        'Govt Schemes': 'ಸರ್ಕಾರಿ ಯೋಜನೆಗಳು',
        'Feedback': 'ಪ್ರತಿಕ್ರಿಯೆ',
        'Feedback Management': 'ಪ್ರತಿಕ್ರಿಯೆ ನಿರ್ವಹಣೆ',
        'My Dashboard': 'ನನ್ನ ಡ್ಯಾಶ್‌ಬೋರ್ಡ್',
        '+ Report Issue': '+ ದೂರು ನೀಡಿ',
        '+ Report Issue at Location': '+ ಈ ಸ್ಥಳದಲ್ಲಿ ದೂರು ನೀಡಿ',
        'Officer Console': 'ಅಧಿಕಾರಿ ಕನ್ಸೋಲ್',
        'District Console': 'ಜಿಲ್ಲಾ ಅಧಿಕಾರಿ ಕನ್ಸೋಲ್',
        'Admin Portal': 'ಆಡಳಿತ ಪೋರ್ಟಲ್',
        'Sign In': 'ಲಾಗಿನ್ ಆಗಿ',
        'Sign Out': 'ಲಾಗ್ ಔಟ್',
        'Citizen Register': 'ನಾಗರಿಕ ನೋಂದಣಿ',
        'Logout': 'ಲಾಗ್ ಔಟ್',
        'Back to Dashboard': 'ಡ್ಯಾಶ್‌ಬೋರ್ಡ್‌ಗೆ ಹಿಂತಿರುಗಿ',
        'Back to Home': 'ಮುಖಪುಟಕ್ಕೆ ಹಿಂತಿರುಗಿ',
        'Dashboard': 'ಡ್ಯಾಶ್‌ಬೋರ್ಡ್',
        'All Bills': 'ಎಲ್ಲಾ ಬಿಲ್‌ಗಳು',

        # Notification Center
        'Notification & Activity Center': 'ಸೂಚನೆ ಮತ್ತು ಚಟುವಟಿಕೆ ಕೇಂದ್ರ',
        'Mark All as Read': 'ಎಲ್ಲವನ್ನೂ ಓದಿದ್ದಾಗಿ ಗುರುತಿಸಿ',
        'Mark as Read': 'ಓದಿದ್ದಾಗಿ ಗುರುತಿಸಿ',
        'View All Notifications': 'ಎಲ್ಲಾ ಸೂಚನೆಗಳನ್ನು ನೋಡಿ',

        # Auth Portal & Role Login Pages
        'Role-Based Access Portal': 'ಪಾತ್ರ ಆಧಾರಿತ ಪ್ರವೇಶ ಪೋರ್ಟಲ್',
        'Choose Your Login Portal': 'ನಿಮ್ಮ ಲಾಗಿನ್ ಪೋರ್ಟಲ್ ಆಯ್ಕೆಮಾಡಿ',
        'Select your SmartGram role to sign in securely to your Gram Panchayat dashboard.': 'ನಿಮ್ಮ ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಡ್ಯಾಶ್‌ಬೋರ್ಡ್‌ಗೆ ಸುರಕ್ಷಿತವಾಗಿ ಲಾಗಿನ್ ಆಗಲು ನಿಮ್ಮ SmartGram ಪಾತ್ರವನ್ನು ಆಯ್ಕೆಮಾಡಿ.',
        'Citizen Login': 'ನಾಗರಿಕ ಲಾಗಿನ್',
        'Report village problems, track complaint status, check scheme eligibility, and view Gram Panchayat budgets.': 'ಗ್ರಾಮದ ಸಮಸ್ಯೆಗಳನ್ನು ವರದಿ ಮಾಡಿ, ದೂರಿನ ಸ್ಥಿತಿಯನ್ನು ಪರಿಶೀಲಿಸಿ, ಯೋಜನೆ ಅರ್ಹತೆಯನ್ನು ಪರಿಶೀಲಿಸಿ ಮತ್ತು ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಬಜೆಟ್ ನೋಡಿ.',
        'Officer Login': 'ಅಧಿಕಾರಿ ಲಾಗಿನ್',
        'Manage assigned Gram Panchayat complaints, verify duplicate reports, log quality inspections, and publish local budgets.': 'ನಿಯೋಜಿತ ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ದೂರುಗಳನ್ನು ನಿರ್ವಹಿಸಿ, ನಕಲಿ ವರದಿಗಳನ್ನು ಪರಿಶೀಲಿಸಿ, ಗುಣಮಟ್ಟದ ತಪಾಸಣೆ ದಾಖಲಿಸಿ ಮತ್ತು ಸ್ಥಳೀಯ ಬಜೆಟ್ ಪ್ರಕಟಿಸಿ.',
        'District Officer Review Login': 'ಜಿಲ್ಲಾ ಅಧಿಕಾರಿ ಪರಿಶೀಲನಾ ಲಾಗಿನ್',
        'Admin Login': 'ಆಡಳಿತಾಧಿಕಾರಿ ಲಾಗಿನ್',
        'Oversee all Gram Panchayats, manage authorized officers, assign complaints, and audit system records.': 'ಎಲ್ಲಾ ಗ್ರಾಮ ಪಂಚಾಯಿತಿಗಳನ್ನು ಮೇಲ್ವಿಚಾರಣೆ ಮಾಡಿ, ಅಧಿಕೃತ ಅಧಿಕಾರಿಗಳನ್ನು ನಿರ್ವಹಿಸಿ, ದೂರುಗಳನ್ನು ನಿಯೋಜಿಸಿ ಮತ್ತು ವ್ಯವಸ್ಥೆಯ ದಾಖಲೆಗಳನ್ನು ಲೆಕ್ಕಪರಿಶೋಧಿಸಿ.',
        'SmartGram • Citizen Portal': 'SmartGram • ನಾಗರಿಕ ಪೋರ್ಟಲ್',
        'Sign in to report issues, track grievances, and access Gram Panchayat services.': 'ಸಮಸ್ಯೆಗಳನ್ನು ವರದಿ ಮಾಡಲು, ದೂರುಗಳನ್ನು ಟ್ರ್ಯಾಕ್ ಮಾಡಲು ಮತ್ತು ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಸೇವೆಗಳನ್ನು ಪಡೆಯಲು ಲಾಗಿನ್ ಆಗಿ.',
        'SmartGram • Gram Panchayat Officer': 'SmartGram • ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಅಧಿಕಾರಿ',
        'Authorized Gram Panchayat Officer access for grievance redressal & governance.': 'ದೂರು ನಿವಾರಣೆ ಮತ್ತು ಆಡಳಿತಕ್ಕಾಗಿ ಅಧಿಕೃತ ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಅಧಿಕಾರಿ ಪ್ರವೇಶ.',
        'SmartGram • Administration': 'SmartGram • ಆಡಳಿತ',
        'Restricted system administration portal for authorized SmartGram administrators.': 'ಅಧಿಕೃತ SmartGram ಆಡಳಿತಾಧಿಕಾರಿಗಳಿಗಾಗಿ ಮೀಸಲಾದ ವ್ಯವಸ್ಥೆ ಆಡಳಿತ ಪೋರ್ಟಲ್.',
        'Officer Email / Username': 'ಅಧಿಕಾರಿ ಇಮೇಲ್ / ಬಳಕೆದಾರ ಹೆಸರು',
        'Admin Email / Username': 'ಆಡಳಿತಾಧಿಕಾರಿ ಇಮೇಲ್ / ಬಳಕೆದಾರ ಹೆಸರು',
        'Login as Citizen': 'ನಾಗರಿಕರಾಗಿ ಲಾಗಿನ್ ಆಗಿ',
        'Login as Officer': 'ಅಧಿಕಾರಿಯಾಗಿ ಲಾಗಿನ್ ಆಗಿ',
        'Login as Admin': 'ಆಡಳಿತಾಧಿಕಾರಿಯಾಗಿ ಲಾಗಿನ್ ಆಗಿ',
        'Forgot Password?': 'ಪಾಸ್‌ವರ್ಡ್ ಮರೆತಿರುವಿರಾ?',
        'Register as Citizen': 'ನಾಗರಿಕರಾಗಿ ನೋಂದಾಯಿಸಿ',
        'Email Address': 'ಇಮೇಲ್ ವಿಳಾಸ',
        'Password': 'ಪಾಸ್‌ವರ್ಡ್',
        'Enter your password': 'ನಿಮ್ಮ ಪಾಸ್‌ವರ್ಡ್ ನಮೂದಿಸಿ',
        'OR': 'ಅಥವಾ',
        'All Login Portals': 'ಎಲ್ಲಾ ಲಾಗಿನ್ ಪೋರ್ಟಲ್‌ಗಳು',
        'Officer accounts are provisioned by the SmartGram Administrator.': 'ಅಧಿಕಾರಿ ಖಾತೆಗಳನ್ನು SmartGram ಆಡಳಿತಾಧಿಕಾರಿಗಳು ರಚಿಸುತ್ತಾರೆ.',
        'Authorized Administrator credentials required. Public registration is disabled.': 'ಅಧಿಕೃತ ಆಡಳಿತಾಧಿಕಾರಿ ವಿವರಗಳು ಅಗತ್ಯವಿದೆ. ಸಾರ್ವಜನಿಕ ನೋಂದಣಿಯನ್ನು ನಿಷ್ಕ್ರಿಯಗೊಳಿಸಲಾಗಿದೆ.',

        # Registration Page
        'New Citizen Registration': 'ಹೊಸ ನಾಗರಿಕ ನೋಂದಣಿ',
        'Register your citizen account to report village problems, track resolution status, and access government schemes.': 'ಗ್ರಾಮದ ಸಮಸ್ಯೆಗಳನ್ನು ವರದಿ ಮಾಡಲು, ಪರಿಹಾರ ಸ್ಥಿತಿಯನ್ನು ಟ್ರ್ಯಾಕ್ ಮಾಡಲು ಮತ್ತು ಸರ್ಕಾರಿ ಯೋಜನೆಗಳನ್ನು ಪಡೆಯಲು ನಿಮ್ಮ ನಾಗರಿಕ ಖಾತೆಯನ್ನು ನೋಂದಾಯಿಸಿ.',
        'Full Name *': 'ಪೂರ್ಣ ಹೆಸರು *',
        'Email Address *': 'ಇಮೇಲ್ ವಿಳಾಸ *',
        'Mobile Number *': 'ಮೊಬೈಲ್ ಸಂಖ್ಯೆ *',
        'District *': 'ಜಿಲ್ಲೆ *',
        'Taluk *': 'ತಾಲ್ಲೂಕು *',
        'Gram Panchayat *': 'ಗ್ರಾಮ ಪಂಚಾಯಿತಿ *',
        'Village Name': 'ಗ್ರಾಮದ ಹೆಸರು',
        'Complete Residential Address': 'ಪೂರ್ಣ ವಾಸಸ್ಥಳದ ವಿಳಾಸ',
        'Create Password *': 'ಪಾಸ್‌ವರ್ಡ್ ರಚಿಸಿ *',
        'Confirm Password *': 'ಪಾಸ್‌ವರ್ಡ್ ದೃಢೀಕರಿಸಿ *',
        'Use letters only. Spaces, hyphens, apostrophes, and periods are allowed.': 'ಅಕ್ಷರಗಳನ್ನು ಮಾತ್ರ ಬಳಸಿ. ಖಾಲಿ ಜಾಗ, ಹೈಫನ್, ಅಪಾಸ್ಟ್ರಫಿ ಮತ್ತು ಬಿಂದುಗಳಿಗೆ ಅನುಮತಿ ಇದೆ.',
        '10-digit Indian mobile number': '10 ಅಂಕಿಯ ಭಾರತೀಯ ಮೊಬೈಲ್ ಸಂಖ್ಯೆ',
        'e.g. Ramesh Kumar': 'ಉದಾ. ರಮೇಶ್ ಕುಮಾರ್',
        'Loading districts...': 'ಜಿಲ್ಲೆಗಳನ್ನು ಲೋಡ್ ಮಾಡಲಾಗುತ್ತಿದೆ...',
        'Account & Data Usage Guidelines': 'ಖಾತೆ ಮತ್ತು ಡೇಟಾ ಬಳಕೆ ಮಾರ್ಗಸೂಚಿಗಳು',
        'Your personal information will be securely stored and used only for SmartGram services.': 'ನಿಮ್ಮ ವೈಯಕ್ತಿಕ ಮಾಹಿತಿಯನ್ನು ಸುರಕ್ಷಿತವಾಗಿ ಸಂಗ್ರಹಿಸಲಾಗುತ್ತದೆ ಮತ್ತು SmartGram ಸೇವೆಗಳಿಗೆ ಮಾತ್ರ ಬಳಸಲಾಗುತ್ತದೆ.',
        'Your submitted complaints and information may be shared with authorized Gram Panchayat officers for resolution.': 'ನೀವು ಸಲ್ಲಿಸಿದ ದೂರುಗಳು ಮತ್ತು ಮಾಹಿತಿಯನ್ನು ಪರಿಹಾರಕ್ಕಾಗಿ ಅಧಿಕೃತ ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಅಧಿಕಾರಿಗಳೊಂದಿಗೆ ಹಂಚಿಕೊಳ್ಳಬಹುದು.',
        'You must provide accurate information and maintain the confidentiality of your account password.': 'ನೀವು ನಿಖರವಾದ ಮಾಹಿತಿಯನ್ನು ನೀಡಬೇಕು ಮತ್ತು ನಿಮ್ಮ ಖಾತೆಯ ಪಾಸ್‌ವರ್ಡ್ ಗೌಪ್ಯತೆಯನ್ನು ಕಾಪಾಡಿಕೊಳ್ಳಬೇಕು.',
        'Terms & Conditions': 'ನಿಯಮಗಳು ಮತ್ತು ಷರತ್ತುಗಳು',
        'Privacy Policy': 'ಗೌಪ್ಯತಾ ನೀತಿ',
        'Please accept the Terms & Conditions and Privacy Policy before completing registration.': 'ನೋಂದಣಿಯನ್ನು ಪೂರ್ಣಗೊಳಿಸುವ ಮೊದಲು ದಯವಿಟ್ಟು ನಿಯಮಗಳು ಮತ್ತು ಷರತ್ತುಗಳು ಹಾಗೂ ಗೌಪ್ಯತಾ ನೀತಿಯನ್ನು ಒಪ್ಪಿಕೊಳ್ಳಿ.',

        # Complaint Submission
        'Register a Village Grievance': 'ಗ್ರಾಮದ ದೂರು ನೋಂದಾಯಿಸಿ',
        'Speak or write your issue. Our AI assistant will automatically classify urgency and route it to your Panchayat officer.': 'ನಿಮ್ಮ ಸಮಸ್ಯೆಯನ್ನು ಮಾತನಾಡಿ ಅಥವಾ ಬರೆಯಿರಿ. ನಮ್ಮ ವ್ಯವಸ್ಥೆಯು ತುರ್ತುಸ್ಥಿತಿಯನ್ನು ಗುರುತಿಸಿ ನಿಮ್ಮ ಪಂಚಾಯಿತಿ ಅಧಿಕಾರಿಗೆ ತಲುಪಿಸುತ್ತದೆ.',
        'Complaint Details': 'ದೂರಿನ ವಿವರಗಳು',
        'Speak Complaint': 'ದೂರನ್ನು ಮಾತನಾಡಿ',
        'Relevant Gram Panchayat *': 'ಸಂಬಂಧಿತ ಗ್ರಾಮ ಪಂಚಾಯಿತಿ *',
        'Your Name (Optional)': 'ನಿಮ್ಮ ಹೆಸರು (ಐಚ್ಛಿಕ)',
        'Mobile Number (Optional)': 'ಮೊಬೈಲ್ ಸಂಖ್ಯೆ (ಐಚ್ಛಿಕ)',
        'Email (Optional)': 'ಇಮೇಲ್ (ಐಚ್ಛಿಕ)',
        'Service Category *': 'ಸೇವಾ ವರ್ಗ *',
        'Subcategory *': 'ಉಪವರ್ಗ *',
        'Grievance Title / Short Subject *': 'ದೂರಿನ ಶೀರ್ಷಿಕೆ / ಸಂಕ್ಷಿಪ್ತ ವಿಷಯ *',
        'Full name': 'ಪೂರ್ಣ ಹೆಸರು',
        '10-digit mobile': '10 ಅಂಕಿಯ ಮೊಬೈಲ್ ಸಂಖ್ಯೆ',
        'e.g. Broken culvert blocking tractor road near canal': 'ಉದಾ. ಕಾಲುವೆಯ ಬಳಿ ಟ್ರ್ಯಾಕ್ಟರ್ ರಸ್ತೆಗೆ ಅಡ್ಡಿಯಾಗಿರುವ ಒಡೆದ ಕಲ್ವರ್ಟ್',
        'Submit Grievance to Panchayat →': 'ಪಂಚಾಯಿತಿಗೆ ದೂರು ಸಲ್ಲಿಸಿ →',

        # Public Tracking
        'Public Grievance Tracking': 'ಸಾರ್ವಜನಿಕ ದೂರು ಟ್ರ್ಯಾಕಿಂಗ್',
        'Enter your unique SmartGram Tracking ID to view the latest status, inspection notes, and timeline.': 'ಇತ್ತೀಚಿನ ಸ್ಥಿತಿ, ತಪಾಸಣೆ ಟಿಪ್ಪಣಿಗಳು ಮತ್ತು ಕಾಲಾನುಕ್ರಮವನ್ನು ನೋಡಲು ನಿಮ್ಮ SmartGram ಟ್ರ್ಯಾಕಿಂಗ್ ಐಡಿ ನಮೂದಿಸಿ.',
        'Enter Tracking ID': 'ಟ್ರ್ಯಾಕಿಂಗ್ ಐಡಿ ನಮೂದಿಸಿ',
        'Search Status': 'ಸ್ಥಿತಿ ಹುಡುಕಿ',
        'Registration Number:': 'ನೋಂದಣಿ ಸಂಖ್ಯೆ:',
        'Officer Update:': 'ಅಧಿಕಾರಿ ನವೀಕರಣ:',
        'Resolution Timeline': 'ಪರಿಹಾರ ಕಾಲಾನುಕ್ರಮ',

        # Citizen Dashboard
        'Citizen': 'ನಾಗರಿಕ',
        '+ File New Grievance': '+ ಹೊಸ ದೂರು ದಾಖಲಿಸಿ',
        'Scheme Finder': 'ಯೋಜನೆ ಹುಡುಕಾಟ',
        'Village Development': 'ಗ್ರಾಮ ಅಭಿವೃದ್ಧಿ',
        'Published Budget Transparency': 'ಪ್ರಕಟಿತ ಬಜೆಟ್ ಪಾರದರ್ಶಕತೆ',
        'Open Budget Portal': 'ಬಜೆಟ್ ಪೋರ್ಟಲ್ ತೆರೆಯಿರಿ',
        'Financial Year:': 'ಆರ್ಥಿಕ ವರ್ಷ:',
        'Allocated:': 'ಹಂಚಿಕೆಯಾದ ಮೊತ್ತ:',
        'Spent:': 'ಖರ್ಚಾದ ಮೊತ್ತ:',
        'Remaining:': 'ಉಳಿದ ಮೊತ್ತ:',
        'Supporting Documents:': 'ಪೂರಕ ದಾಖಲೆಗಳು:',
        'No published budget records are available for your Gram Panchayat.': 'ನಿಮ್ಮ ಗ್ರಾಮ ಪಂಚಾಯಿತಿಗೆ ಯಾವುದೇ ಪ್ರಕಟಿತ ಬಜೆಟ್ ದಾಖಲೆಗಳು ಲಭ್ಯವಿಲ್ಲ.',

        # Officer Dashboard
        'GP Officer': 'ಗ್ರಾ.ಪಂ. ಅಧಿಕಾರಿ',
        'Manage Grievances': 'ದೂರುಗಳನ್ನು ನಿರ್ವಹಿಸಿ',
        'Grievance Management': 'ದೂರು ನಿರ್ವಹಣೆ',
        'Duplicate Reports': 'ನಕಲಿ ವರದಿಗಳು',
        'Field Visit Map': 'ಕ್ಷೇತ್ರ ಭೇಟಿ ನಕ್ಷೆ',
        'Budget Management': 'ಬಜೆಟ್ ನಿರ್ವಹಣೆ',
        'Submit Bill': 'ಬಿಲ್ ಸಲ್ಲಿಸಿ',
        'Scheme Management': 'ಯೋಜನೆ ನಿರ್ವಹಣೆ',
        'Rejected Budget Bills': 'ತಿರಸ್ಕರಿಸಿದ ಬಜೆಟ್ ಬಿಲ್‌ಗಳು',
        'Total Active Complaints': 'ಒಟ್ಟು ಸಕ್ರಿಯ ದೂರುಗಳು',
        'Pending Review': 'ಪರಿಶೀಲನೆಗೆ ಬಾಕಿ',
        'Work In Progress': 'ಕಾಮಗಾರಿ ಪ್ರಗತಿಯಲ್ಲಿದೆ',
        'Resolved Grievances': 'ಪರಿಹರಿಸಿದ ದೂರುಗಳು',
        'Duplicate Complaints': 'ನಕಲಿ ದೂರುಗಳು',
        'Pending Duplicate Reviews': 'ಬಾಕಿ ನಕಲಿ ದೂರು ಪರಿಶೀಲನೆಗಳು',
        'High / Critical Urgency': 'ತುರ್ತು / ಗಂಭೀರ ದೂರುಗಳು',

        # Admin Dashboard
        'Administrator': 'ಆಡಳಿತಾಧಿಕಾರಿ',
        'District Administration & Oversight': 'ಜಿಲ್ಲಾ ಆಡಳಿತ ಮತ್ತು ಮೇಲ್ವಿಚಾರಣೆ',
        'Platform-wide oversight of Gram Panchayats, officer allocations, capital expenditure, grievance redressal, and citizen notifications.': 'ಗ್ರಾಮ ಪಂಚಾಯಿತಿಗಳು, ಅಧಿಕಾರಿಗಳ ನಿಯೋಜನೆ, ಬಂಡವಾಳ ವೆಚ್ಚ, ದೂರು ನಿವಾರಣೆ ಮತ್ತು ನಾಗರಿಕ ಸೂಚನೆಗಳ ವೇದಿಕೆ-ವ್ಯಾಪಿ ಮೇಲ್ವಿಚಾರಣೆ.',
        'Manage Citizens': 'ನಾಗರಿಕರ ನಿರ್ವಹಣೆ',
        'Manage Panchayats': 'ಪಂಚಾಯಿತಿಗಳ ನಿರ್ವಹಣೆ',
        'Manage Officers': 'ಅಧಿಕಾರಿಗಳ ನಿರ್ವಹಣೆ',
        'District Accountability': 'ಜಿಲ್ಲಾ ಹೊಣೆಗಾರಿಕೆ',
        'Monitor Budgets': 'ಬಜೆಟ್ ಮೇಲ್ವಿಚಾರಣೆ',
        'Verify Bills': 'ಬಿಲ್‌ಗಳನ್ನು ಪರಿಶೀಲಿಸಿ',
        'Monitor Schemes': 'ಯೋಜನೆಗಳ ಮೇಲ್ವಿಚಾರಣೆ',
        'Sanction Projects': 'ಯೋಜನೆಗಳಿಗೆ ಮಂಜೂರಾತಿ',
        'Email Notification Monitor': 'ಇಮೇಲ್ ಸೂಚನೆ ಮೇಲ್ವಿಚಾರಣೆ',
        'Manage Notices': 'ಸೂಚನೆಗಳ ನಿರ್ವಹಣೆ',
        'Portal Settings': 'ಪೋರ್ಟಲ್ ಸೆಟ್ಟಿಂಗ್‌ಗಳು',
        'Website Feedback': 'ವೆಬ್‌ಸೈಟ್ ಪ್ರತಿಕ್ರಿಯೆ',
        'Analytics & Reports': 'ವಿಶ್ಲೇಷಣೆ ಮತ್ತು ವರದಿಗಳು',
        'Gram Panchayats': 'ಗ್ರಾಮ ಪಂಚಾಯಿತಿಗಳು',
        'Panchayat Officers': 'ಪಂಚಾಯಿತಿ ಅಧಿಕಾರಿಗಳು',
        'Registered Citizens': 'ನೋಂದಾಯಿತ ನಾಗರಿಕರು',
        'Total Development Budget Sanctioned': 'ಮಂಜೂರಾದ ಒಟ್ಟು ಅಭಿವೃದ್ಧಿ ಬಜೆಟ್',
        'Citizens': 'ನಾಗರಿಕರು',
        'Officers': 'ಅಧಿಕಾರಿಗಳು',

        # Budget & Map
        'Public Budget Transparency Portal': 'ಸಾರ್ವಜನಿಕ ಬಜೆಟ್ ಪಾರದರ್ಶಕತೆ ಪೋರ್ಟಲ್',
        'Open tracking of Gram Panchayat development funds, expenditure, and live project completion.': 'ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಅಭಿವೃದ್ಧಿ ನಿಧಿ, ವೆಚ್ಚ ಮತ್ತು ಕಾಮಗಾರಿಗಳ ಪ್ರಗತಿಯ ಮುಕ್ತ ಟ್ರ್ಯಾಕಿಂಗ್.',
        'Sanctioned Budget:': 'ಮಂಜೂರಾದ ಬಜೆಟ್:',
        'Spent to Date:': 'ಇಲ್ಲಿಯವರೆಗೆ ಖರ್ಚಾದದ್ದು:',
        'Works Monitored:': 'ಮೇಲ್ವಿಚಾರಣೆಯ ಕಾಮಗಾರಿಗಳು:',
        'Fund Utilization': 'ನಿಧಿ ಬಳಕೆ',
        'Published Gram Panchayat Budget Records': 'ಪ್ರಕಟಿತ ಗ್ರಾಮ ಪಂಚಾಯಿತಿ ಬಜೆಟ್ ದಾಖಲೆಗಳು',
        'Village Problem GIS Map': 'ಗ್ರಾಮದ ಸಮಸ್ಯೆಗಳ ಜಿಐಎಸ್ ನಕ್ಷೆ',
        'Geographic distribution of reported village problems across Gram Panchayats.': 'ಗ್ರಾಮ ಪಂಚಾಯಿತಿಗಳಲ್ಲಿ ವರದಿಯಾದ ಗ್ರಾಮದ ಸಮಸ್ಯೆಗಳ ಭೌಗೋಳಿಕ ವಿತರಣೆ.',
        'District': 'ಜಿಲ್ಲೆ',
        'Taluk': 'ತಾಲ್ಲೂಕು',
        'Gram Panchayat': 'ಗ್ರಾಮ ಪಂಚಾಯಿತಿ',
        'Service Category': 'ಸೇವಾ ವರ್ಗ',
        'Status': 'ಸ್ಥಿತಿ',
        'Apply Filter': 'ಫಿಲ್ಟರ್ ಅನ್ವಯಿಸಿ',
        'Reset': 'ಮರುಹೊಂದಿಸಿ',

        # Government Schemes
        'Citizen Welfare Guidance': 'ನಾಗರಿಕ ಕಲ್ಯಾಣ ಮಾರ್ಗದರ್ಶನ',
        'Government Scheme Eligibility Checker': 'ಸರ್ಕಾರಿ ಯೋಜನೆ ಅರ್ಹತೆ ಪರಿಶೀಲಕ',
        'Answer a few simple questions below. SmartGram will instantly scan government welfare databases and identify benefits you qualify for.': 'ಕೆಳಗಿನ ಕೆಲವು ಸರಳ ಪ್ರಶ್ನೆಗಳಿಗೆ ಉತ್ತರಿಸಿ. SmartGram ತಕ್ಷಣವೇ ನಿಮಗೆ ಅರ್ಹವಿರುವ ಸರ್ಕಾರಿ ಕಲ್ಯಾಣ ಯೋಜನೆಗಳನ್ನು ಗುರುತಿಸುತ್ತದೆ.',
        '1-Minute Eligibility Questionnaire (Non-Sensitive)': '1 ನಿಮಿಷದ ಅರ್ಹತಾ ಪ್ರಶ್ನಾವಳಿ (ಸುರಕ್ಷಿತ)',
        'No Aadhaar or bank details required': 'ಆಧಾರ್ ಅಥವಾ ಬ್ಯಾಂಕ್ ವಿವರಗಳ ಅಗತ್ಯವಿಲ್ಲ',
        'Age of Applicant (Years) *': 'ಅರ್ಜಿದಾರರ ವಯಸ್ಸು (ವರ್ಷಗಳಲ್ಲಿ) *',
        'Gender *': 'ಲಿಂಗ *',
        'Primary Occupation *': 'ಪ್ರಮುಖ ಉದ್ಯೋಗ *',
        'Annual Family Income (₹) *': 'ವಾರ್ಷಿಕ ಕುಟುಂಬ ಆದಾಯ (₹) *',
        'Agricultural Land Holding': 'ಕೃಷಿ ಭೂಮಿ ಹೊಂದಿರುವಿಕೆ',
        'Current House Type': 'ಪ್ರಸ್ತುತ ಮನೆಯ ಪ್ರಕಾರ',

        # Bill Verification
        'Authorized Bill Verification': 'ಅಧಿಕೃತ ಬಿಲ್ ಪರಿಶೀಲನೆ',
        'Review supporting records within your authorized scope. Automatic checks are advisory only.': 'ನಿಮ್ಮ ಅಧಿಕೃತ ವ್ಯಾಪ್ತಿಯಲ್ಲಿರುವ ಪೂರಕ ದಾಖಲೆಗಳನ್ನು ಪರಿಶೀಲಿಸಿ. ಸ್ವಯಂಚಾಲಿತ ಪರಿಶೀಲನೆಗಳು ಸಲಹಾ ಸ್ವರೂಪದವು ಮಾತ್ರ.',
        'Bill': 'ಬಿಲ್',
        'Panchayat': 'ಪಂಚಾಯಿತಿ',
        'Project / Vendor': 'ಯೋಜನೆ / ವೆಂಡರ್',
        'Payment': 'ಪಾವತಿ',
        'Amount': 'ಮೊತ್ತ',
        'Submitted By': 'ಸಲ್ಲಿಸಿದವರು',
        'Review': 'ಪರಿಶೀಲಿಸಿ',
        'No bills match this filter.': 'ಈ ಫಿಲ್ಟರ್‌ಗೆ ಯಾವುದೇ ಬಿಲ್‌ಗಳು ಹೊಂದಿಕೆಯಾಗಿಲ್ಲ.',
        'Bill Details': 'ಬಿಲ್ ವಿವರಗಳು',
        'Project': 'ಯೋಜನೆ',
        'Vendor / Beneficiary': 'ವೆಂಡರ್ / ಫಲಾನುಭವಿ',
        'Payment Type': 'ಪಾವತಿ ಪ್ರಕಾರ',
        'Transaction ID / UTR': 'ವಹಿವಾಟು ಐಡಿ / ಯುಟಿಆರ್',
        'Transaction Date': 'ವಹಿವಾಟು ದಿನಾಂಕ',
        'Invoice Number': 'ಇನ್‌ವಾಯ್ಸ್ ಸಂಖ್ಯೆ',
        'Previous Rejection Reason:': 'ಹಿಂದಿನ ತಿರಸ್ಕಾರದ ಕಾರಣ:',
        'Officer Correction Remarks:': 'ಅಧಿಕಾರಿ ತಿದ್ದುಪಡಿ ಟಿಪ್ಪಣಿಗಳು:',
        'Extracted Information': 'ಹೊರತೆಗೆದ ಮಾಹಿತಿ',
        'Uncertain / Unreadable Fields:': 'ಅಸ್ಪಷ್ಟ / ಓದಲಾಗದ ಕ್ಷೇತ್ರಗಳು:',
        'Matching Fields': 'ಹೊಂದಿಕೆಯಾಗುವ ಕ್ಷೇತ್ರಗಳು',
        'Mismatches / Unreadable / Warnings': 'ಹೊಂದಾಣಿಕೆಯಿಲ್ಲದವು / ಅಸ್ಪಷ್ಟ / ಎಚ್ಚರಿಕೆಗಳು',
        'Documents': 'ದಾಖಲೆಗಳು',
        'Receipt and Payment Evidence': 'ರಸೀದಿ ಮತ್ತು ಪಾವತಿ ಪುರಾವೆ',
        'Document Version History (Old vs New Comparison)': 'ದಾಖಲೆ ಆವೃತ್ತಿ ಇತಿಹಾಸ (ಹಳೆಯ vs ಹೊಸ ಹೋಲಿಕೆ)',
        'Verification Action': 'ಪರಿಶೀಲನಾ ಕ್ರಮ',
        'Admin final approval checklist': 'ಆಡಳಿತಾಧಿಕಾರಿ ಅಂತಿಮ ಅನುಮೋದನೆ ಪರಿಶೀಲನಾಪಟ್ಟಿ',
        'I opened and reviewed the original receipt.': 'ನಾನು ಮೂಲ ರಸೀದಿಯನ್ನು ತೆರೆದು ಪರಿಶೀಲಿಸಿದ್ದೇನೆ.',
        'I checked the AI-extracted details against the receipt.': 'ನಾನು ರಸೀದಿಯೊಂದಿಗೆ ಹೊರತೆಗೆದ ವಿವರಗಳನ್ನು ಹೋಲಿಸಿ ಪರಿಶೀಲಿಸಿದ್ದೇನೆ.',
        'I reviewed independent payment evidence.': 'ನಾನು ಸ್ವತಂತ್ರ ಪಾವತಿ ಪುರಾವೆಯನ್ನು ಪರಿಶೀಲಿಸಿದ್ದೇನೆ.',
        'I confirmed the amount and beneficiary match authorized records.': 'ಮೊತ್ತ ಮತ್ತು ಫಲಾನುಭವಿ ಅಧಿಕೃತ ದಾಖಲೆಗಳೊಂದಿಗೆ ಹೊಂದಿಕೆಯಾಗುತ್ತವೆ ಎಂದು ನಾನು ದೃಢೀಕರಿಸಿದ್ದೇನೆ.',
        'I confirm this final approval decision.': 'ಈ ಅಂತಿಮ ಅನುಮೋದನೆ ನಿರ್ಧಾರವನ್ನು ನಾನು ದೃಢೀಕರಿಸುತ್ತೇನೆ.',
        'Bank / Cashbook / Voucher Reference': 'ಬ್ಯಾಂಕ್ / ನಗದು ಪುಸ್ತಕ / ವೋಚರ್ ಉಲ್ಲೇಖ',
        'Required before approval for online/cash payments': 'ಆನ್‌ಲೈನ್/ನಗದು ಪಾವತಿಗಳ ಅನುಮೋದನೆಗೆ ಮೊದಲು ಅಗತ್ಯವಿದೆ',
        'Verifier Remarks': 'ಪರಿಶೀಲಕರ ಟಿಪ್ಪಣಿಗಳು',
        'Required for rejection or correction': 'ತಿರಸ್ಕಾರ ಅಥವಾ ತಿದ್ದುಪಡಿಗೆ ಅಗತ್ಯವಿದೆ',
        'Approve and Verify': 'ಅನುಮೋದಿಸಿ ಮತ್ತು ಪರಿಶೀಲಿಸಿ',
        'Request Correction': 'ತಿದ್ದುಪಡಿ ಕೋರಿ',
        'Reject': 'ತಿರಸ್ಕರಿಸಿ',
        'Immutable Audit History': 'ಬದಲಾಯಿಸಲಾಗದ ಲೆಕ್ಕಪರಿಶೋಧನಾ ಇತಿಹಾಸ',
        'Preview': 'ಪೂರ್ವವೀಕ್ಷಣೆ',
        'Download': 'ಡೌನ್‌ಲೋಡ್',

        # Common Statuses & Actions
        'Pending': 'ಬಾಕಿ ಇದೆ',
        'Assigned': 'ನಿಯೋಜಿಸಲಾಗಿದೆ',
        'In Progress': 'ಪ್ರಗತಿಯಲ್ಲಿದೆ',
        'Resolved': 'ಪರಿಹರಿಸಲಾಗಿದೆ',
        'Rejected': 'ತಿರಸ್ಕರಿಸಲಾಗಿದೆ',
        'Verified': 'ಪರಿಶೀಲಿಸಲಾಗಿದೆ',
        'Submitted': 'ಸಲ್ಲಿಸಲಾಗಿದೆ',
        'Resubmitted': 'ಮರುಸಲ್ಲಿಸಲಾಗಿದೆ',
        'RESUBMITTED': 'ಮರುಸಲ್ಲಿಸಲಾಗಿದೆ',
        'Under Review': 'ಪರಿಶೀಲನೆಯಲ್ಲಿದೆ',
        'Needs Correction': 'ತಿದ್ದುಪಡಿ ಅಗತ್ಯವಿದೆ',
        'Filter': 'ಫಿಲ್ಟರ್',
        'Search': 'ಹುಡುಕಿ',
        'Submit': 'ಸಲ್ಲಿಸಿ',
        'Cancel': 'ರದ್ದುಮಾಡಿ',
        'Save': 'ಉಳಿಸಿ',
        'Delete': 'ಅಳಿಸಿ',
        'View Details →': 'ವಿವರಗಳನ್ನು ನೋಡಿ →',
        'Open →': 'ತೆರೆಯಿರಿ →',
        'Track Grievance': 'ದೂರಿನ ಸ್ಥಿತಿ ಪರಿಶೀಲಿಸಿ',
        'Report Village Problem': 'ಗ್ರಾಮದ ಸಮಸ್ಯೆಯನ್ನು ವರದಿ ಮಾಡಿ',
        'Complaint Registered': 'ದೂರು ನೋಂದಾಯಿಸಲಾಗಿದೆ',
        'Complaint Assigned': 'ದೂರು ನಿಯೋಜಿಸಲಾಗಿದೆ',
        'Complaint Rejected': 'ದೂರು ತಿರಸ್ಕರಿಸಲಾಗಿದೆ',
        'Complaint Resolved': 'ದೂರು ಪರಿಹರಿಸಲಾಗಿದೆ',
        'Public Budget': 'ಸಾರ್ವಜನಿಕ ಬಜೆಟ್',
        'Government Schemes': 'ಸರ್ಕಾರಿ ಯೋಜನೆಗಳು',
    }
    for en_val, kn_val in extra_pairs.items():
        en_to_kn.setdefault(en_val, kn_val)
        kn_to_en.setdefault(kn_val, en_val)

    return {
        'keys': TRANSLATIONS,
        'en_to_kn': en_to_kn,
        'kn_to_en': kn_to_en,
    }
