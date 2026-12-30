import os
import re
import json
import base64
import logging
import random
import time
import zlib
import importlib
from datetime import datetime
import requests
from config import Config

logger = logging.getLogger(__name__)
VISION_SEVERITIES = {'Low', 'Medium', 'High', 'Critical'}
GEMINI_API_BASE_URL = 'https://generativelanguage.googleapis.com/v1beta'
GEMINI_CONNECT_TIMEOUT_SECONDS = 10
GEMINI_READ_TIMEOUT_SECONDS = 110
GEMINI_MAX_RETRIES = 3
GEMINI_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
GEMINI_ANALYSIS_REQUIRED_TEXT_FIELDS = (
    'detected_issue',
    'damage_type',
    'affected_infrastructure',
    'safety_risks',
    'image_quality',
    'recommended_action',
    'explanation',
)

class GeminiAPIError(Exception):
    def __init__(self, status_code, message, attempt):
        super().__init__(message)
        self.status_code = status_code
        self.attempt = attempt

def _safe_error_message(message):
    safe_message = str(message)
    if Config.GEMINI_API_KEY:
        safe_message = safe_message.replace(Config.GEMINI_API_KEY, '[REDACTED]')
    safe_message = re.sub(
        r'\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b',
        '[REDACTED_EMAIL]',
        safe_message,
        flags=re.IGNORECASE,
    )
    safe_message = re.sub(r'\b(?:\+?\d[\d\s().-]{7,}\d)\b', '[REDACTED_PHONE]', safe_message)
    return safe_message[:1000]

def _provider_error_message(response, sensitive_values=()):
    try:
        error = response.json().get('error', {})
        message = error.get('message') or response.reason
    except (ValueError, AttributeError):
        message = response.reason or 'Gemini returned an HTTP error.'
    for sensitive_value in sensitive_values:
        if sensitive_value and len(sensitive_value) >= 3:
            message = str(message).replace(sensitive_value, '[REDACTED_INPUT]')
    return _safe_error_message(message)

def _gemini_generate_content(payload, tracking_id=None, sensitive_values=(), read_timeout=None, max_retries=None):
    model_name = Config.GEMINI_MODEL
    endpoint = f"{GEMINI_API_BASE_URL}/models/{model_name}:generateContent"
    effective_read_timeout = GEMINI_READ_TIMEOUT_SECONDS if read_timeout is None else max(1, int(read_timeout))
    effective_max_retries = GEMINI_MAX_RETRIES if max_retries is None else max(0, int(max_retries))
    timeout = (GEMINI_CONNECT_TIMEOUT_SECONDS, effective_read_timeout)

    for attempt in range(1, effective_max_retries + 2):
        started = time.monotonic()
        try:
            response = requests.post(
                endpoint,
                params={'key': Config.GEMINI_API_KEY},
                headers={'Content-Type': 'application/json'},
                json=payload,
                timeout=timeout,
            )
        except (requests.Timeout, requests.ConnectionError) as error:
            duration = time.monotonic() - started
            message = _safe_error_message(error)
            logger.warning(
                "Gemini request failed: status=none error=%s duration_seconds=%.2f "
                "attempt=%s model=%s tracking_id=%s",
                message, duration, attempt, model_name, tracking_id or 'unavailable',
            )
            if attempt > effective_max_retries:
                raise GeminiAPIError(None, message, attempt) from error
        except requests.RequestException as error:
            duration = time.monotonic() - started
            message = _safe_error_message(error)
            logger.error(
                "Gemini request failed: status=none error=%s duration_seconds=%.2f "
                "attempt=%s model=%s tracking_id=%s",
                message, duration, attempt, model_name, tracking_id or 'unavailable',
            )
            raise GeminiAPIError(None, message, attempt) from error
        else:
            duration = time.monotonic() - started
            if response.status_code in GEMINI_RETRYABLE_STATUS_CODES:
                message = _provider_error_message(response, sensitive_values)
                logger.warning(
                    "Gemini request failed: status=%s error=%s duration_seconds=%.2f "
                    "attempt=%s model=%s tracking_id=%s",
                    response.status_code, message, duration, attempt,
                    model_name, tracking_id or 'unavailable',
                )
                if attempt > effective_max_retries:
                    raise GeminiAPIError(response.status_code, message, attempt)
            elif not response.ok:
                message = _provider_error_message(response, sensitive_values)
                logger.error(
                    "Gemini request failed: status=%s error=%s duration_seconds=%.2f "
                    "attempt=%s model=%s tracking_id=%s",
                    response.status_code, message, duration, attempt,
                    model_name, tracking_id or 'unavailable',
                )
                raise GeminiAPIError(response.status_code, message, attempt)
            else:
                logger.info(
                    "Gemini request succeeded: status=%s duration_seconds=%.2f "
                    "attempt=%s model=%s tracking_id=%s",
                    response.status_code, duration, attempt,
                    model_name, tracking_id or 'unavailable',
                )
                return response

        backoff_seconds = min(0.5 * (2 ** (attempt - 1)), 4.0)
        time.sleep(backoff_seconds + random.uniform(0.0, 0.5))

    raise GeminiAPIError(None, 'Gemini request exhausted retry attempts.', effective_max_retries + 1)

def _generate_content_text(payload, tracking_id=None, sensitive_values=(), read_timeout=None, max_retries=None):
    response = _gemini_generate_content(
        payload,
        tracking_id=tracking_id,
        sensitive_values=sensitive_values,
        read_timeout=read_timeout,
        max_retries=max_retries,
    )
    try:
        return response.json()['candidates'][0]['content']['parts'][0]['text'].strip()
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise ValueError('Gemini returned a response without generated text.') from error

def generate_gemini_text(prompt, tracking_id=None):
    """Make a simple text-only Gemini request through the shared resilient client."""
    return _generate_content_text(
        {'contents': [{'parts': [{'text': prompt}]}]},
        tracking_id=tracking_id,
    )

def verify_gemini_model():
    """Return whether the configured model supports generateContent for this API key."""
    if not Config.GEMINI_API_KEY:
        return False
    response = requests.get(
        f'{GEMINI_API_BASE_URL}/models',
        params={'key': Config.GEMINI_API_KEY},
        timeout=(GEMINI_CONNECT_TIMEOUT_SECONDS, 30),
    )
    response.raise_for_status()
    models = response.json().get('models', [])
    expected_name = f"models/{Config.GEMINI_MODEL}"
    return any(
        model.get('name') == expected_name
        and 'generateContent' in model.get('supportedGenerationMethods', [])
        for model in models
    )

def _vision_json(raw):
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
    return json.loads(raw)

def _validate_vision_analysis(parsed):
    if not isinstance(parsed, dict):
        raise ValueError('Gemini image analysis must be a JSON object.')
    for field in GEMINI_ANALYSIS_REQUIRED_TEXT_FIELDS:
        if not isinstance(parsed.get(field), str) or not parsed[field].strip():
            raise ValueError(f'Gemini image analysis is missing valid {field}.')
    if parsed.get('severity') not in VISION_SEVERITIES:
        raise ValueError('Gemini image analysis returned an invalid severity.')
    confidence = parsed.get('confidence')
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise ValueError('Gemini image analysis returned an invalid confidence score.')
    if parsed.get('description_match') not in {'matches', 'partial', 'mismatch', 'unclear'}:
        raise ValueError('Gemini image analysis returned an invalid description comparison.')
    if not isinstance(parsed.get('mismatch_detected'), bool):
        raise ValueError('Gemini image analysis returned an invalid mismatch flag.')
    if parsed.get('verification_status') not in {'Verified', 'Manual Verification'}:
        raise ValueError('Gemini image analysis returned an invalid verification status.')
    if parsed['image_quality'].strip().lower() not in {'clear', 'partially clear', 'unclear'}:
        raise ValueError('Gemini image analysis returned an invalid image quality.')

    mismatch_detected = (
        parsed['mismatch_detected']
        or parsed['description_match'] in {'mismatch', 'unclear'}
        or parsed['image_quality'].strip().lower() == 'unclear'
        or parsed['verification_status'] == 'Manual Verification'
    )
    return {
        'status': 'completed',
        **{
            field: parsed[field].strip()
            for field in GEMINI_ANALYSIS_REQUIRED_TEXT_FIELDS
        },
        'severity': parsed['severity'],
        'image_quality': parsed['image_quality'].strip().lower(),
        'confidence': float(parsed['confidence']),
        'description_match': parsed['description_match'],
        'mismatch_detected': int(mismatch_detected),
        'verification_status': 'Manual Verification' if mismatch_detected else 'Verified',
        'model_name': Config.GEMINI_MODEL,
        'error_message': None,
    }

def analyze_complaint_image(image_path, title, description, category, tracking_id=None):
    """Analyze a real complaint photograph with Gemini Vision."""
    request_started = time.monotonic()
    if not Config.GEMINI_API_KEY:
        logger.warning(
            "Gemini image analysis unavailable: status=not_configured error=API key is not configured "
            "duration_seconds=0.00 attempt=0 model=%s tracking_id=%s",
            Config.GEMINI_MODEL, tracking_id or 'unavailable',
        )
        return {
            'status': 'unavailable',
            'error_message': 'Gemini API key is not configured.',
            'verification_status': 'Pending',
            'model_name': Config.GEMINI_MODEL,
        }

    try:
        with open(image_path, 'rb') as image_file:
            image_bytes = image_file.read()
        if not image_bytes:
            raise ValueError('The uploaded image is empty.')

        if image_bytes.startswith(b'\xff\xd8\xff'):
            mime_type = 'image/jpeg'
        elif image_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
            mime_type = 'image/png'
        elif len(image_bytes) >= 12 and image_bytes[:4] == b'RIFF' and image_bytes[8:12] == b'WEBP':
            mime_type = 'image/webp'
        else:
            raise ValueError('The uploaded file is not a supported image.')

        prompt = f"""You are SmartGram analyzing a citizen complaint photograph.
Complaint category: {category}
Complaint title: {title}
Citizen description: {description}

Inspect the actual photograph and compare it with the citizen description.
Return only valid JSON with:
{{
  "detected_issue": "specific visible issue",
  "damage_type": "type of damage or condition",
  "affected_infrastructure": "what infrastructure is affected",
  "severity": "Low|Medium|High|Critical",
  "safety_risks": "visible safety risks or none",
  "image_quality": "clear|partially clear|unclear",
  "recommended_action": "recommended inspection or repair action",
  "explanation": "brief evidence-based explanation",
  "confidence": 0.0,
  "description_match": "matches|partial|mismatch|unclear",
  "mismatch_detected": false,
  "verification_status": "Verified|Manual Verification"
}}

Use Manual Verification for suspicious, irrelevant, unclear, or mismatched photographs.
Do not diagnose people or make legal conclusions. Never say the complaint is resolved or rejected."""
        payload = {
                "contents": [{
                    "parts": [
                        {
                            "inline_data": {
                                "mime_type": mime_type,
                                "data": base64.b64encode(image_bytes).decode("ascii")
                            }
                        },
                        {"text": prompt}
                    ]
                }],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json"
                }
        }
        parsed = _vision_json(_generate_content_text(
            payload,
            tracking_id=tracking_id,
            sensitive_values=(title, description),
        ))
        return _validate_vision_analysis(parsed)
    except (GeminiAPIError, ValueError, OSError, KeyError, IndexError, TypeError) as error:
        error_message = _safe_error_message(error)
        logger.error(
            "Gemini image analysis unavailable: status=%s error=%s duration_seconds=%.2f "
            "attempt=%s retries_max=%s model=%s tracking_id=%s",
            getattr(error, 'status_code', 'invalid_response'),
            error_message,
            time.monotonic() - request_started,
            getattr(error, 'attempt', 0),
            GEMINI_MAX_RETRIES,
            Config.GEMINI_MODEL,
            tracking_id or 'unavailable',
        )
        return {
            'status': 'unavailable',
            'error_message': error_message,
            'verification_status': 'Pending',
            'model_name': Config.GEMINI_MODEL,
        }


BUDGET_RECEIPT_FIELDS = (
    'bill_number', 'invoice_number', 'vendor_name', 'vendor_address', 'gstin',
    'bill_date', 'total_amount', 'tax_amount', 'payment_mode', 'transaction_reference',
)

_DISALLOWED_OCR_TOKENS = {
    'png', 'jpg', 'jpeg', 'webp', 'pdf', 'gif', 'bmp', 'tiff',
    'ihdr', 'iend', 'idat', 'jfif', 'exif', 'riff', 'xref',
    'obj', 'endobj', 'stream', 'endstream', 'null', 'none', 'n/a', 'na', 'unknown',
}


def _decode_pdf_literal_string(raw_bytes):
    if raw_bytes.startswith(b'\xfe\xff'):
        return raw_bytes[2:].decode('utf-16-be', errors='ignore')
    out = bytearray()
    i = 0
    n = len(raw_bytes)
    while i < n:
        ch = raw_bytes[i]
        if ch == 92 and i + 1 < n:  # backslash escape
            nxt = raw_bytes[i + 1]
            if nxt in (110, 114, 116):  # n, r, t
                out.append(32)
                i += 2
                continue
            if nxt in (40, 41, 92):  # (, ), \
                out.append(nxt)
                i += 2
                continue
            i += 2
            continue
        out.append(ch)
        i += 1
    return out.decode('latin-1', errors='ignore')


def _extract_pdf_text(pdf_bytes):
    """Extract printed text from uncompressed or FlateDecode PDF content streams."""
    if not pdf_bytes or not pdf_bytes.startswith(b'%PDF-'):
        return ''
    text_chunks = []
    for match in re.finditer(rb'stream\r?\n(.*?)\r?\nendstream', pdf_bytes, re.DOTALL):
        stream_data = match.group(1)
        candidates = [stream_data]
        try:
            candidates.insert(0, zlib.decompress(stream_data))
        except zlib.error:
            pass

        for chunk in candidates:
            if b'BT' not in chunk and b'Tj' not in chunk and b'TJ' not in chunk:
                continue
            for literal in re.finditer(rb'\(([^()]*(?:\\.[^()]*)*)\)\s*(?:Tj|\'|")', chunk):
                decoded = _decode_pdf_literal_string(literal.group(1)).strip()
                if decoded:
                    text_chunks.append(decoded)
            for array_match in re.finditer(rb'\[(.*?)\]\s*TJ', chunk, re.DOTALL):
                parts = [
                    _decode_pdf_literal_string(item.group(1))
                    for item in re.finditer(rb'\(([^()]*(?:\\.[^()]*)*)\)', array_match.group(1))
                ]
                joined = ''.join(parts).strip()
                if joined:
                    text_chunks.append(joined)
            break
    return '\n'.join(text_chunks)


def _extract_image_text_local(image_bytes):
    """Optional local OCR with image preprocessing when Pillow + pytesseract are installed."""
    try:
        from io import BytesIO
        PIL_Image = importlib.import_module('PIL.Image')
        PIL_ImageOps = importlib.import_module('PIL.ImageOps')
        pytesseract = importlib.import_module('pytesseract')
    except ImportError:
        return ''

    try:
        image = PIL_Image.open(BytesIO(image_bytes))
        image = PIL_ImageOps.exif_transpose(image)
        if image.mode != 'L':
            image = image.convert('L')
        width, height = image.size
        if max(width, height) < 1200:
            scale = 2
            image = image.resize((width * scale, height * scale))
        image = PIL_ImageOps.autocontrast(image)
        return pytesseract.image_to_string(image, config='--psm 6') or ''
    except Exception:
        return ''


def _normalize_date_string(value):
    if not value:
        return None
    raw = str(value).strip()
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%Y/%m/%d', '%d %b %Y', '%d %B %Y'):
        try:
            return datetime.strptime(raw, fmt).strftime('%Y-%m-%d')
        except ValueError:
            continue
    return raw


def _sanitize_extracted_field(field, value):
    if value is None:
        return None
    cleaned = re.sub(r'\s+', ' ', str(value)).strip(' :#-')
    if not cleaned or cleaned.casefold() in _DISALLOWED_OCR_TOKENS:
        return None
    if field in {'bill_number', 'invoice_number', 'transaction_reference'}:
        if len(cleaned) < 2 or cleaned.casefold() in _DISALLOWED_OCR_TOKENS:
            return None
        return cleaned[:80]
    if field == 'gstin':
        candidate = cleaned.upper().replace(' ', '')
        if re.fullmatch(r'[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]', candidate):
            return candidate
        if re.fullmatch(r'[0-9A-Z]{15}', candidate):
            return candidate
        return None
    if field == 'bill_date':
        return _normalize_date_string(cleaned)
    if field in {'total_amount', 'tax_amount'}:
        numeric = re.sub(r'[^\d.]', '', str(cleaned).replace(',', ''))
        if not numeric:
            return None
        try:
            parsed = float(numeric)
            return round(parsed, 2) if parsed > 0 else None
        except ValueError:
            return None
    if field == 'payment_mode':
        upper = cleaned.upper()
        for mode in ('CASH', 'UPI', 'NEFT', 'RTGS', 'CHEQUE'):
            if mode in upper:
                return 'Cash' if mode == 'CASH' else ('Cheque' if mode == 'CHEQUE' else mode)
        return None
    return cleaned[:160]


def _receipt_text_extract(raw_text):
    """Best-effort local OCR/text extraction from real decoded PDF/OCR text only."""
    text = re.sub(r'[ \t]+', ' ', raw_text or '').strip()
    if not text:
        return {field: None for field in BUDGET_RECEIPT_FIELDS}

    def find(pattern):
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        return match.group(1).strip(' :#-') if match else None

    raw_extracted = {
        'bill_number': find(r'(?:bill\s*(?:no|number)|receipt\s*(?:no|number))\s*[:#-]?\s*([A-Z0-9][A-Z0-9/_.-]{2,40})'),
        'invoice_number': find(r'(?:tax\s*)?invoice\s*(?:no|number|#)?\s*[:#-]?\s*([A-Z0-9][A-Z0-9/_.-]{2,40})'),
        'vendor_name': find(r'(?:vendor|seller|supplier|beneficiary|issued\s*by|m/s)\s*(?:name)?\s*[:#-]?\s*([A-Za-z0-9][A-Za-z0-9 &().,/-]{2,80})'),
        'vendor_address': find(r'(?:vendor|seller|supplier)?\s*address\s*[:#-]?\s*([^\n;|]{5,120})'),
        'gstin': find(r'GSTIN\s*[:#-]?\s*([0-9A-Z]{15})'),
        'bill_date': find(r'(?:bill|invoice|transaction|receipt)?\s*date\s*[:#-]?\s*([0-9]{1,4}[-/.][0-9]{1,2}[-/.][0-9]{1,4})'),
        'total_amount': find(r'(?:grand\s*total|total\s*amount|amount\s*paid|net\s*amount|total)\s*[:#-]?\s*(?:INR|Rs\.?|₹)?\s*([0-9,]+(?:\.\d{1,2})?)'),
        'tax_amount': find(r'(?:total\s*)?(?:GST|CGST\+SGST|IGST|tax)\s*(?:amount)?\s*[:#-]?\s*(?:INR|Rs\.?|₹)?\s*([0-9,]+(?:\.\d{1,2})?)'),
        'payment_mode': find(r'(?:payment\s*mode|mode\s*of\s*payment|paid\s*via|payment\s*type)\s*[:#-]?\s*(Cash|UPI|NEFT|RTGS|Cheque)'),
        'transaction_reference': find(r'(?:UTR\s*(?:no|number)?|UPI\s*(?:ref|id)|transaction\s*(?:id|ref|reference)|reference\s*(?:no|number))\s*[:#-]?\s*([A-Z0-9][A-Z0-9/_-]{4,40})'),
    }
    return {
        field: _sanitize_extracted_field(field, value)
        for field, value in raw_extracted.items()
    }


def _receipt_compare(entered, extracted, duplicate_findings=()):
    matching = []
    mismatching = []
    missing = []

    comparisons = (
        ('bill_number', 'Bill number'),
        ('invoice_number', 'Invoice number'),
        ('vendor_name', 'Vendor name'),
        ('gstin', 'GSTIN'),
        ('transaction_date', 'Bill date'),
        ('payment_type', 'Payment mode'),
        ('transaction_id', 'Transaction reference'),
    )
    for entered_key, label in comparisons:
        expected = entered.get(entered_key)
        extracted_key = {
            'transaction_date': 'bill_date',
            'payment_type': 'payment_mode',
            'transaction_id': 'transaction_reference',
        }.get(entered_key, entered_key)
        actual = extracted.get(extracted_key)
        if not expected and entered_key in {'gstin', 'invoice_number', 'transaction_id'}:
            if actual:
                matching.append(f'{label} (detected)')
            continue
        if not actual:
            missing.append(label)
            continue
        norm_expected = str(expected or '').strip().casefold()
        norm_actual = str(actual).strip().casefold()
        if entered_key == 'transaction_date':
            norm_expected = (_normalize_date_string(expected) or '').casefold()
            norm_actual = (_normalize_date_string(actual) or '').casefold()
        if norm_expected == norm_actual:
            matching.append(label)
        else:
            mismatching.append({'field': label, 'entered': expected, 'extracted': actual})

    entered_amount = entered.get('transaction_amount')
    extracted_amount = extracted.get('total_amount')
    if extracted_amount is None or extracted_amount == '':
        missing.append('Total amount')
    else:
        try:
            parsed_amount = float(str(extracted_amount).replace(',', ''))
            if abs(float(entered_amount) - parsed_amount) <= 0.01:
                matching.append('Total amount')
            else:
                mismatching.append({'field': 'Total amount', 'entered': entered_amount, 'extracted': parsed_amount})
        except (TypeError, ValueError):
            mismatching.append({'field': 'Total amount', 'entered': entered_amount, 'extracted': extracted_amount})

    warnings = [
        'AI confidence is not proof of authenticity.',
        'Final verification requires an independent human/admin decision.',
    ]
    warnings.extend(duplicate_findings)
    if mismatching:
        warnings.append('One or more entered fields do not match the extracted document data.')
    if missing:
        warnings.append('Some requested document fields were not readable or were not present.')
    return matching, mismatching, missing, warnings


def _compute_document_confidence(extracted, raw_field_confidence, document_quality, analysis_status):
    core_fields = (
        'bill_number', 'invoice_number', 'vendor_name', 'bill_date',
        'total_amount', 'payment_mode', 'transaction_reference',
    )
    field_confidence = {}
    uncertain_fields = []

    for field in BUDGET_RECEIPT_FIELDS:
        value = extracted.get(field)
        if value is None:
            field_confidence[field] = 0.0
            if field in core_fields:
                uncertain_fields.append(field)
            continue
        raw_score = raw_field_confidence.get(field) if isinstance(raw_field_confidence, dict) else None
        if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
            score = max(0.0, min(float(raw_score), 0.98))
        else:
            score = 0.85 if analysis_status == 'gemini' else 0.72
        field_confidence[field] = round(score, 2)
        if score < 0.65:
            uncertain_fields.append(field)

    extracted_core_count = sum(1 for field in core_fields if extracted.get(field) is not None)
    if extracted_core_count == 0 or document_quality == 'unreadable':
        overall = 0.1 if extracted_core_count == 0 else 0.15
        return overall, field_confidence, uncertain_fields

    coverage = extracted_core_count / len(core_fields)
    avg_conf = sum(field_confidence[f] for f in core_fields if extracted.get(f) is not None) / extracted_core_count
    quality_factor = {'clear': 1.0, 'partially_clear': 0.78, 'unreadable': 0.25}.get(document_quality, 0.85)
    overall = max(0.1, min(round(coverage * avg_conf * quality_factor, 3), 0.95))
    return overall, field_confidence, uncertain_fields


def analyze_budget_receipt_documents(file_paths, entered, duplicate_findings=(), tracking_id=None):
    """Analyze budget documents without making an authenticity or approval decision."""
    combined_text = ''
    parts = []
    for label, path in (file_paths or {}).items():
        try:
            with open(path, 'rb') as document:
                content = document.read()
            extension = os.path.splitext(path)[1].lower()
            if extension == '.pdf':
                extracted_text = _extract_pdf_text(content)
                if extracted_text:
                    combined_text += f'\n{extracted_text[:20000]}'
            elif extension in {'.jpg', '.jpeg', '.png', '.webp'}:
                ocr_text = _extract_image_text_local(content)
                if ocr_text:
                    combined_text += f'\n{ocr_text[:20000]}'

            mime_type = {
                '.pdf': 'application/pdf', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                '.png': 'image/png', '.webp': 'image/webp',
            }.get(extension)
            if mime_type and content:
                parts.append({'inline_data': {'mime_type': mime_type, 'data': base64.b64encode(content).decode('ascii')}})
        except OSError:
            continue

    extracted = _receipt_text_extract(combined_text)
    analysis_status = 'local'
    model_name = 'local-ocr-text-extract'
    provider_warning = []
    raw_field_confidence = {}
    document_quality = 'partially_clear' if any(extracted.values()) else 'unreadable'

    if Config.GEMINI_API_KEY and parts:
        prompt = f"""You are assisting a government budget document reviewer.
Inspect the supplied receipt/invoice/payment documents (including rotated, scanned, or photographed pages) and extract ONLY actual printed or written text.
Never return file formats or extensions (such as PNG, JPG, JPEG, WEBP, PDF) as field values.
Return null when a field is absent or unreadable. Do not guess. Do not decide authenticity, payment success, fraud, or approval.
Entered values for comparison: {json.dumps(entered, ensure_ascii=False)}
Return strictly valid JSON with this exact schema:
{{"bill_number":null,"invoice_number":null,"vendor_name":null,"vendor_address":null,"gstin":null,"bill_date":"YYYY-MM-DD or null","total_amount":null,"tax_amount":null,"payment_mode":"Cash|UPI|NEFT|RTGS|Cheque|null","transaction_reference":null,"field_confidence":{{"bill_number":0.0,"invoice_number":0.0,"vendor_name":0.0,"vendor_address":0.0,"gstin":0.0,"bill_date":0.0,"total_amount":0.0,"tax_amount":0.0,"payment_mode":0.0,"transaction_reference":0.0}},"confidence":0.0,"warnings":[],"document_quality":"clear|partially_clear|unreadable"}}"""
        try:
            raw = _generate_content_text(
                {
                    'contents': [{'parts': parts + [{'text': prompt}]}],
                    'generationConfig': {'temperature': 0.1, 'responseMimeType': 'application/json'},
                },
                tracking_id=tracking_id,
                sensitive_values=tuple(str(value) for value in entered.values() if value),
                read_timeout=Config.GEMINI_DOCUMENT_TIMEOUT_SECONDS,
                max_retries=Config.GEMINI_DOCUMENT_MAX_RETRIES,
            )
            parsed = _vision_json(raw)
            if isinstance(parsed, dict):
                for field in BUDGET_RECEIPT_FIELDS:
                    sanitized = _sanitize_extracted_field(field, parsed.get(field))
                    if sanitized is not None:
                        extracted[field] = sanitized
                raw_field_confidence = parsed.get('field_confidence') or {}
                document_quality = str(parsed.get('document_quality') or 'partially_clear').strip().lower()
                if document_quality not in {'clear', 'partially_clear', 'unreadable'}:
                    document_quality = 'partially_clear'
                provider_warning = list(parsed.get('warnings') or [])
                if document_quality == 'unreadable':
                    provider_warning.append('AI marked at least one document as unreadable.')
                analysis_status = 'gemini'
                model_name = Config.GEMINI_MODEL
        except (GeminiAPIError, ValueError, OSError, KeyError, IndexError, TypeError) as error:
            provider_warning.append(f'External document analysis unavailable: {_safe_error_message(error)}')

    ai_confidence, field_confidence, uncertain_fields = _compute_document_confidence(
        extracted, raw_field_confidence, document_quality, analysis_status
    )
    matching, mismatching, missing, warnings = _receipt_compare(entered, extracted, duplicate_findings)
    warnings.extend(provider_warning)
    return {
        'analysis_status': analysis_status,
        'model_name': model_name,
        'document_quality': document_quality,
        'extracted_information': extracted,
        'field_confidence': field_confidence,
        'uncertain_fields': uncertain_fields,
        'matching_fields': matching,
        'mismatching_fields': mismatching,
        'missing_fields': missing,
        'warning_indicators': list(dict.fromkeys(warnings)),
        'confidence_score': ai_confidence,
        'authenticity_decision': 'MANUAL_REVIEW_REQUIRED',
        'payment_decision': 'EXTERNAL_VERIFICATION_REQUIRED',
        'analyzed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }

def classify_complaint_ai(title, description, selected_category=None, use_external=True):
    """
    Classifies a complaint into category, subcategory, urgency, priority score, and brief summary.
    Works via OpenAI/Gemini if API key is set, or through an intelligent rule-based NLP engine.
    """
    combined_text = f"{title}\n{description}".strip()

    # Check Google Gemini
    if use_external and Config.GEMINI_API_KEY:
        try:
            prompt = f"""You are an AI assistant for SmartGram, a village governance platform.
Classify this citizen complaint:
Title: {title}
Description: {description}

 Categorize every issue as "Village Problems" and choose exactly one subcategory:
 "Roads", "Drinking Water", "Electricity", "Drainage", "Sanitation", or "Other Village Problems".
Assign urgency: "Low", "Medium", "High", or "Critical".
Assign priority_score as an integer from 1 to 100.
Provide subcategory and a concise one-sentence summary.

Return only valid JSON:
{{"category":"...","subcategory":"...","urgency":"...","priority_score":85,"confidence":0.95,"summary":"..."}}"""
            raw = _generate_content_text({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "responseMimeType": "application/json"
                    }
                }, sensitive_values=(title, description))
            parsed = json.loads(raw)
            if (
                parsed.get("category") == "Village Problems"
                and parsed.get("subcategory") in {
                    "Roads", "Drinking Water", "Electricity", "Drainage",
                    "Sanitation", "Other Village Problems"
                }
            ):
                parsed["priority_score"] = max(1, min(100, int(parsed.get("priority_score", 50))))
                return parsed
        except Exception as e:
            error_message = str(e)
            if Config.GEMINI_API_KEY:
                error_message = error_message.replace(Config.GEMINI_API_KEY, "[REDACTED]")
            print(f"[AI Service] Gemini API error/fallback: {error_message}")
    
    # Check if OpenAI is configured
    if use_external and Config.OPENAI_API_KEY:
        try:
            openai_module = importlib.import_module('openai')
            OpenAI = openai_module.OpenAI
            client = OpenAI(api_key=Config.OPENAI_API_KEY)
            prompt = f"""You are an AI assistant for a village governance platform 'SmartGram'.
Classify the following citizen complaint:
Title: {title}
Description: {description}

Categorize every issue as 'Village Problems' and choose exactly one subcategory:
'Roads', 'Drinking Water', 'Electricity', 'Drainage', 'Sanitation', or 'Other Village Problems'.
Assign urgency: 'Low', 'Medium', 'High', or 'Critical'.
Assign priority score: 1 to 100.
Provide appropriate subcategory and a 1-sentence concise summary.

Respond STRICTLY in valid JSON format:
{{
  "category": "...",
  "subcategory": "...",
  "urgency": "...",
  "priority_score": 85,
  "confidence": 0.95,
  "summary": "..."
}}
"""
            response = client.chat.completions.create(
                model="gpt-3.5-turbo",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2,
                max_tokens=250
            )
            raw = response.choices[0].message.content
            parsed = json.loads(raw)
            if (
                parsed.get("category") == "Village Problems"
                and parsed.get("subcategory") in {
                    "Roads", "Drinking Water", "Electricity", "Drainage",
                    "Sanitation", "Other Village Problems"
                }
            ):
                parsed["priority_score"] = max(1, min(100, int(parsed.get("priority_score", 50))))
                parsed["confidence"] = max(0.0, min(1.0, float(parsed.get("confidence", 0.7))))
                return parsed
        except Exception as e:
            print(f"[AI Service] OpenAI API error/fallback: {e}")

    # Intelligent Local NLP Fallback Engine
    lower = combined_text.lower()
    
    # Village-only classification fallback. The output is constrained to the six
    # citizen-facing complaint categories even when complaint wording is unusual.
    category = 'Village Problems'
    if any(w in lower for w in ['drain', 'sewer', 'gutter', 'overflow', 'waterlogging', 'stormwater']):
        subcategory = 'Drainage'
    elif any(w in lower for w in ['garbage', 'waste', 'trash', 'litter', 'cleaning', 'sanitation', 'toilet', 'sewage']):
        subcategory = 'Sanitation'
    elif any(w in lower for w in ['drinking water', 'water supply', 'tap', 'tank', 'borewell', 'handpump', 'pipeline', 'water pipe', 'contaminated water']):
        subcategory = 'Drinking Water'
    elif any(w in lower for w in ['electricity', 'power', 'transformer', 'wire', 'spark', 'streetlight', 'street light', 'lamp', 'light pole']):
        subcategory = 'Electricity'
    elif any(w in lower for w in ['road', 'pothole', 'bridge', 'culvert', 'footpath', 'pavement', 'lane']):
        subcategory = 'Roads'
    else:
        subcategory = 'Other Village Problems'

    # Urgency & Priority Detection
    critical_signals = ['danger', 'hazard', 'spark', 'electric shock', 'collapsed', 'contaminated', 'poison', 'fire', 'emergency', 'flooded', 'accident']
    high_signals = ['broken', 'urgent', 'blocked', 'overflowing', 'unsafe', 'severely', 'children at risk', 'no water for 3 days', 'no power for 2 days', 'mosquitoes']
    
    if any(sig in lower for sig in critical_signals):
        urgency = 'Critical'
        priority_score = 95
        confidence = 0.95
    elif any(sig in lower for sig in high_signals):
        urgency = 'High'
        priority_score = 80
        confidence = 0.90
    elif len(combined_text) > 40:
        urgency = 'Medium'
        priority_score = 65
        confidence = 0.85
    else:
        urgency = 'Low'
        priority_score = 45
        confidence = 0.80

    # Auto Summary Generation
    clean_desc = re.sub(r'\s+', ' ', description).strip()
    summary = clean_desc[:120] + ('...' if len(clean_desc) > 120 else '')

    return {
        "category": category,
        "subcategory": subcategory,
        "urgency": urgency,
        "priority_score": priority_score,
        "confidence": confidence,
        "summary": summary
    }

def generate_ai_development_suggestions_for_panchayat(db_conn, panchayat_id):
    """
    Analyzes complaint patterns, cluster frequencies, and severity for a given Panchayat
    to generate actionable, prioritized village development recommendations for Officers/Admins.
    """
    cursor = db_conn.cursor()
    cursor.execute("""
        SELECT category, subcategory, COUNT(*) as count, AVG(ai_priority_score) as avg_score,
               GROUP_CONCAT(title, ' || ') as complaint_titles
        FROM complaints
        WHERE panchayat_id = ?
        GROUP BY category, subcategory
        ORDER BY count DESC, avg_score DESC
    """, (panchayat_id,))
    grouped_complaints = cursor.fetchall()

    suggestions = []
    
    for row in grouped_complaints:
        cat = row['category']
        subcat = row['subcategory']
        count = row['count']
        avg_score = row['avg_score'] or 60
        titles = row['complaint_titles']

        if 'Water' in subcat or 'Water' in cat:
            title = f"Solar Piped Drinking Water Network & Filtration Unit"
            sector = "Drinking Water & Sanitation"
            action = f"Install a deep borewell with dual-powered solar pump, multi-stage iron/fluoride filtration plant, and distribution tap network."
            est_budget = 850000.0 + (count * 150000.0)
            priority = min(98, int(avg_score + count * 5))
            rationale = f"Analyzed {count} recent complaints regarding drinking water scarcity, pipe leaks, or murky handpump water."
        elif 'Road' in subcat or 'Culvert' in subcat:
            title = f"All-Weather CC Road & Box Culvert Reconstruction"
            sector = "Roads & Connectivity"
            action = f"Pave a 1.2 km cement concrete road with a reinforced RCC culvert to provide all-weather village connectivity."
            est_budget = 1400000.0 + (count * 200000.0)
            priority = min(95, int(avg_score + count * 6))
            rationale = f"Multiple citizen reports ({count}) highlighting damaged road surface, potholes, and broken culverts."
        elif 'Drain' in subcat:
            title = f"Covered Pucca Drainage & Solid Waste Composting Shed"
            sector = "Village Drainage"
            action = f"Construct covered concrete stormwater drainage with silt catch-pits and restore safe wastewater flow."
            est_budget = 750000.0 + (count * 120000.0)
            priority = min(92, int(avg_score + count * 5))
            rationale = f"{count} reports identify wastewater overflow or blocked village drains."
        elif 'Sanitation' in subcat:
            title = f"Village Cleanliness & Solid Waste Collection Improvement"
            sector = "Sanitation"
            action = f"Improve door-to-door waste collection, provide covered community bins, and establish a monitored segregation and composting point."
            est_budget = 500000.0 + (count * 90000.0)
            priority = min(90, int(avg_score + count * 5))
            rationale = f"{count} reports identify sanitation, waste collection, or cleanliness improvements for the village."
        elif 'Electricity' in subcat:
            title = f"Village Electricity Reliability & Public Lighting Upgrade"
            sector = "Electricity"
            action = f"Inspect the local distribution network, repair unsafe or damaged connections, and upgrade failed public lighting."
            est_budget = 480000.0 + (count * 60000.0)
            priority = min(88, int(avg_score + count * 4))
            rationale = f"Detected {count} reports of village power interruption or failed public lighting."
        else:
            title = f"Integrated Village Community Infrastructure Enhancement"
            sector = "Rural Development"
            action = f"Undertake targeted civic improvements based on citizen grievances in {subcat}."
            est_budget = 500000.0
            priority = 70
            rationale = f"{count} complaints registered under {cat} - {subcat}."

        suggestions.append({
            "panchayat_id": panchayat_id,
            "suggestion_title": title,
            "sector": sector,
            "rationale": rationale,
            "suggested_action": action,
            "estimated_budget": est_budget,
            "priority_score": priority
        })

    return suggestions
