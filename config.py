import os
from urllib.parse import urlsplit

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

def load_local_env():
    env_path = os.path.join(BASE_DIR, '.env')
    if not os.path.isfile(env_path):
        return
    with open(env_path, 'r', encoding='utf-8') as env_file:
        for raw_line in env_file:
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value

load_local_env()

_vercel_env = os.environ.get('VERCEL_ENV', '').strip().lower()
_flask_env = os.environ.get('FLASK_ENV', '').strip().lower()
_is_vercel = os.environ.get('VERCEL', '').strip().lower() in {'1', 'true', 'yes'}
_is_deployed = (
    _vercel_env in {'production', 'preview'}
    or _flask_env == 'production'
    or (_is_vercel and _vercel_env != 'development')
)
_secret_key = os.environ.get('SECRET_KEY')
if not _secret_key:
    if _is_deployed:
        raise RuntimeError(
            'Set a stable SECRET_KEY environment variable for deployed SmartGram instances.'
        )
    _secret_key = 'smartgram-local-development-only-do-not-use-in-production'


def env_bool(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {'1', 'true', 'yes', 'on'}:
        return True
    if normalized in {'0', 'false', 'no', 'off'}:
        return False
    raise ValueError(f'{name} must be a boolean value.')


class Config:
    SECRET_KEY = _secret_key
    DATABASE = os.path.join(BASE_DIR, 'smartgram.db')
    UPLOAD_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads')
    DEPLOYMENT_HTTPS = _is_deployed
    PREFERRED_URL_SCHEME = 'https' if _is_deployed else 'http'
    COMPLAINT_PHOTO_MAX_BYTES = 10 * 1024 * 1024
    COMPLAINT_VIDEO_MAX_MB = int(os.environ.get('COMPLAINT_VIDEO_MAX_MB', '20'))
    if COMPLAINT_VIDEO_MAX_MB < 1:
        raise ValueError('COMPLAINT_VIDEO_MAX_MB must be at least 1 MB.')
    COMPLAINT_VIDEO_MAX_BYTES = COMPLAINT_VIDEO_MAX_MB * 1024 * 1024
    MAX_CONTENT_LENGTH = max(64 * 1024 * 1024, (COMPLAINT_VIDEO_MAX_MB + 10) * 1024 * 1024)
    OFFLINE_MAX_PHOTO_BYTES = 10 * 1024 * 1024
    OFFLINE_MAX_PHOTOS = 3
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf', 'mp3', 'wav', 'ogg', 'mp4', 'mov', 'webm'}
    SUPABASE_URL = os.environ.get('SUPABASE_URL', '')
    SUPABASE_ANON_KEY = os.environ.get('SUPABASE_ANON_KEY', '')
    SUPABASE_SERVICE_ROLE_KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY', '')
    
    # Session Cookie Security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = _is_deployed
    WTF_CSRF_TIME_LIMIT = None
    
    # External API Keys (configured via environment, with graceful local fallback)
    OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY', '')
    GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', '')
    GEMINI_MODEL = os.environ.get('GEMINI_MODEL', 'gemini-flash-latest')
    GEMINI_DOCUMENT_TIMEOUT_SECONDS = int(os.environ.get('GEMINI_DOCUMENT_TIMEOUT_SECONDS', '25'))
    GEMINI_DOCUMENT_MAX_RETRIES = int(os.environ.get('GEMINI_DOCUMENT_MAX_RETRIES', '1'))

    MAIL_SERVER = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', '587'))
    MAIL_USE_TLS = env_bool('MAIL_USE_TLS', True)
    MAIL_USE_SSL = env_bool('MAIL_USE_SSL', False)
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER', '')
    MAIL_ENABLED = env_bool('MAIL_ENABLED', False)
    MAIL_TIMEOUT = int(os.environ.get('MAIL_TIMEOUT', '10'))
    if MAIL_TIMEOUT < 1:
        raise ValueError('MAIL_TIMEOUT must be a positive number of seconds.')
    RESET_BASE_URL = os.environ.get('RESET_BASE_URL', '').strip().rstrip('/')
    SMARTGRAM_BASE_URL = os.environ.get('SMARTGRAM_BASE_URL', '').strip().rstrip('/')
    APPLICATION_BASE_URL = os.environ.get('APPLICATION_BASE_URL', '').strip().rstrip('/')
    PUBLIC_BASE_URL = os.environ.get('PUBLIC_BASE_URL', '').strip().rstrip('/')
    VERCEL_ENV = _vercel_env
    VERCEL_URL = os.environ.get('VERCEL_URL', '').strip()
    VERCEL_PROJECT_PRODUCTION_URL = os.environ.get('VERCEL_PROJECT_PRODUCTION_URL', '').strip()


DISALLOWED_PUBLIC_HOSTS = {'localhost', '127.0.0.1', '::1', '0.0.0.0'}


def is_disallowed_public_host(hostname):
    normalized = (hostname or '').strip().strip('[]').lower()
    if not normalized:
        return True
    return normalized in DISALLOWED_PUBLIC_HOSTS or normalized.endswith('.localhost')


def validate_public_base_url(value, var_name='PUBLIC_BASE_URL', require_https=False):
    candidate = (value or '').strip().rstrip('/')
    if not candidate:
        return ''
    parsed = urlsplit(candidate)
    if (
        parsed.scheme not in {'http', 'https'}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f'{var_name} must be an absolute HTTP(S) URL.')
    if require_https and parsed.scheme != 'https':
        raise ValueError(f'{var_name} must use https in deployed environments.')
    if is_disallowed_public_host(parsed.hostname):
        raise ValueError(
            f'{var_name} cannot use localhost or loopback addresses ({parsed.hostname}).'
        )
    base_path = parsed.path.rstrip('/')
    return f'{parsed.scheme}://{parsed.netloc}{base_path}'


def resolve_public_base_url():
    candidates = [
        ('PUBLIC_BASE_URL', getattr(Config, 'PUBLIC_BASE_URL', '')),
        ('RESET_BASE_URL', getattr(Config, 'RESET_BASE_URL', '')),
        ('SMARTGRAM_BASE_URL', getattr(Config, 'SMARTGRAM_BASE_URL', '')),
        ('APPLICATION_BASE_URL', getattr(Config, 'APPLICATION_BASE_URL', '')),
    ]
    for var_name, raw_value in candidates:
        if raw_value and raw_value.strip():
            return validate_public_base_url(
                raw_value,
                var_name=var_name,
                require_https=bool(getattr(Config, 'DEPLOYMENT_HTTPS', False)),
            )

    if _is_vercel:
        vercel_host = ''
        if getattr(Config, 'VERCEL_ENV', '') == 'production':
            vercel_host = getattr(Config, 'VERCEL_PROJECT_PRODUCTION_URL', '')
        if not vercel_host:
            vercel_host = getattr(Config, 'VERCEL_URL', '')
        if vercel_host:
            vercel_host = vercel_host.strip().removeprefix('https://').removeprefix('http://').rstrip('/')
            return validate_public_base_url(
                f'https://{vercel_host}',
                var_name='VERCEL_URL',
                require_https=True,
            )

    return ''
