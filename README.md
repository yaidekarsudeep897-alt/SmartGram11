# SMARTGRAM - Village Development System
### Digital Governance Platform Connecting Citizens, Gram Panchayats & Administration

SmartGram is a digital governance platform designed to make local rural governance accessible, transparent, and responsive. It connects **Citizens**, **Gram Panchayat Officers**, **ASHA Karyakarte**, and **District Administrators** to report civic issues, monitor public development budgets, inspect schools, and access welfare schemes and health camps.

The Panchayat directory is imported from `data/karnataka_gram_panchayats.csv` (5,949 LGD records across Karnataka's 31 districts). Startup imports are repeatable and add missing directory records without creating demo users or sample activity.

---

## 🌟 Key Highlights & Implementation Matrix

| # | Document Feature | Implementation Details |
|---|---|---|
| 1 | **Complaint Management** | Full multi-category grievance submission, unique tracking IDs (`SG-KA-YYYY-xxxxxx`) and district registration numbers (`KA-DIS-xxxxxx`), before/after photos, progress stepper, and citizen 5-star resolution rating. Citizens can report potential duplicates for officer review; approved duplicates remain in history but are excluded from active workloads. |
| 2 | **AI Complaint Classification** | Real-time classification engine: predicts category, subcategory, urgency (`Low`, `Medium`, `High`, `Critical`), priority score (1-100), and auto-generates summaries. Supports OpenAI/Gemini with smart local heuristic NLP fallback. |
| 3 | **Village Problem Map** | Interactive Leaflet.js & OpenStreetMap GIS interface with color-coded pins, cluster view, filters by Panchayat/category/status, and clickable popups. Also includes GPS geolocation and map picker for complaint filing. |
| 4 | **Voice-Based Complaint Registration** | Integrated Web Speech API (`SpeechRecognition` / `webkitSpeechRecognition`) supporting English and Hindi (`en-IN` / `hi-IN`) with microphone pulse animation, live transcription, and editable text. |
| 5 | **Public Budget Transparency** | Real-time tracking of sanctioned funds vs expenditure, interactive Chart.js sector breakdown, contractor details, and live project completion bars (0% - 100%). |
| 6 | **AI-Based Development Suggestions** | Pattern analysis engine that clusters recurring grievances by ward and frequency to propose structured civil works with estimated budgets, priorities, and 1-click conversion to official projects. |
| 7 | **Govt Scheme Eligibility Checker** | Interactive non-sensitive wizard (Age, Gender, Occupation, Income, Land, Housing) evaluating against central & state schemes (PM-Kisan, PMAY-G, Jal Jeevan, Ayushman Bharat, MGNREGA, PM Ujjwala), with a unique official application or website link on every scheme card. |
| 7a | **Officer Budget & Scheme Management** | Gram Panchayat officers create, edit, publish, and unpublish real budget records and government schemes for their assigned Panchayat, including validated supporting documents and official URLs. |
| 8 | **Development Work Quality Inspection** | Quality audit module recording construction stage (Foundation, Masonry, Installation, Finishing), 1-5 star quality score, geo-tagged photos, corrective action notices, and public citizen feedback. |
| 9 | **School Development Module** | Directory of village schools, infrastructure checklist badges (drinking water, separate girls/boys toilets, electricity, labs), and school problem reporting. |
| 10 | **ASHA Health Camp Management** | ASHA Workers create, edit, publish, cancel, complete, and monitor medical camps within their assigned Gram Panchayat; citizens register for free appointment slips with unique digital token IDs; ASHA Workers track capacity and attendance. |
| 11 | **Notifications & Status Updates** | Real-time in-app notifications and Gmail SMTP complaint-registration email with delivery-submission logs and authorized retries. |
| 12 | **Global Website Feedback** | Citizen feedback for the full SmartGram platform with module selection, three 1-5 star ratings, categories, comments, optional image attachments, personal feedback history, and officer/admin status management. |
| 13 | **Administration & Reports** | Management of Panchayats, officer account provisioning, system-wide analytics, resolution velocity, and 1-click export to CSV. |
| 13 | **Advanced Offline Mode** | Installable PWA shell, private IndexedDB work queue, offline citizen complaints/photos, assigned officer work, idempotent synchronization, and server-checked conflicts. |

---

## 👥 User Roles & Access Control

1. **Citizen:**
   - Sign up / log in with email or phone.
   - Choose relevant Gram Panchayat.
   - Report village, school, or health problems via text or voice.
   - Interactive map location picker with GPS geolocation.
   - Track grievance timeline and submit feedback/rating upon resolution.
   - Report a complaint as a duplicate of an eligible complaint in the same Gram Panchayat and view the officer's decision.
   - Check welfare scheme eligibility and register for health camps.

2. **Village / Panchayat Officer (VDO / Gram Sevak):**
   - **Strict Access Control**: Officers strictly access records assigned to their Gram Panchayat.
   - Update complaint status (`Pending` &rarr; `Assigned` &rarr; `In Progress` &rarr; `Resolved` / `Rejected`).
   - Compare and approve/reject duplicate reports only within the assigned Gram Panchayat.
   - Add field inspection notes, resolution reports, and proof photos.
   - View GIS field route map to plan on-site visits.
   - Run AI complaint pattern analysis to formulate development proposals.
   - Record construction quality inspections and update school infrastructure audits.
   - Manage grievance and development-work responsibilities only within the assigned Gram Panchayat.

3. **ASHA Karyakarte:**
   - Dedicated dashboard, profile, health-camp calendar, camp management, citizen registrations, and monthly reports.
   - Create, edit, publish, cancel, and complete camps only within the assigned Gram Panchayat.
   - Publish immediately without administrator approval and monitor registered citizen attendance.

4. **District Administration:**
   - Platform-wide oversight across all Gram Panchayats.
   - Manage Gram Panchayat records, census population, and budget allocations.
   - Provision and assign Officer accounts.
   - Sanction master development projects.
   - Search email notification history, view database-backed delivery-submission statistics, and retry eligible messages.
   - Export grievance reports to CSV.
   - Create and manage ASHA Worker accounts, assign villages and Gram Panchayats, and monitor all camps and registrations.

---

## 🔑 Accounts

The application does not create default or demo accounts. Citizens can register from the sign-in page, but the submitted role cannot change their account from Citizen. Provision the first Admin locally from the project root:

```powershell
.\.venv\Scripts\python.exe -m flask --app app init-admin
```

The command prompts for the Admin name and email and reads the password without echoing it. It initializes only when no Admin exists, rejects an email already used by another account, and stores the password using Werkzeug's password hash. Further Officer accounts are provisioned by an Admin. ASHA Worker accounts are provisioned separately through the Admin ASHA management page and assigned to a village and Gram Panchayat.

---

## 🚀 Quickstart Guide

### 1. Requirements
- Python 3.10+ (Flask, Werkzeug, SQLite3 built-in)
- A modern browser with IndexedDB and Service Worker support.
- HTTPS for installation and offline use in production (localhost is treated as a secure context).

### 2. Run the Application
```bash
python run.py
```
Open **`http://127.0.0.1:5000`** in your web browser.
Sign in while online at least once on each device to initialize offline storage. In supported browsers, use the browser's install option to install SmartGram. The app shell is generic and public; authenticated pages and API responses are never service-worker cached.

### Advanced Offline Mode
- Offline work is partitioned by the signed-in user and Gram Panchayat. Do not use offline mode on a shared device; signing out clears local work.
- Synchronization starts on app startup and connectivity restoration. Use **Sync now** or **Retry failed items** for manual control. A valid signed-in session is required; the server rechecks role, assignment, Gram Panchayat, and record versions.
- An officer action based on a stale complaint is retained as a conflict for review. The officer may rebase it against the current server version or discard it.
- `database.init_db()` applies the offline-sync and complaint-email migrations idempotently; existing complaint records and identifiers are preserved.
- `database.init_db()` also applies migration `003_duplicate_complaint_management.sql`; it safely adds the `DUPLICATE` complaint status, preserves existing complaint and child records, and creates the duplicate-report and decision-email tables. Test the migration on a database copy before deploying to an existing production database.
- Offline mode requires a previous online visit. It does not cache login/logout pages, private dashboards, API responses, or attachment URLs.

### Production security configuration
Before deployment, set a long, randomly generated `SECRET_KEY` environment variable and run with `FLASK_ENV=production`. SmartGram intentionally refuses to start in production mode without this secret. Serve the application over HTTPS so secure session cookies and PWA installation work correctly.

### Gemini complaint image analysis
Set `GEMINI_API_KEY` in the server environment to enable Gemini Vision analysis. `GEMINI_MODEL` optionally selects the Gemini model and defaults to `gemini-flash-latest`. Requests use the existing Gemini `v1beta` API, a 110-second read timeout, and up to three retries for temporary service failures and network timeouts. Failed or invalid analyses remain unavailable for officer verification; complaint records and uploaded photographs are retained.

### Gmail complaint-registration email
Email is disabled by default, and automated tests use mocked SMTP. Complaint records and identifiers are committed before SMTP is contacted. If email is disabled or SMTP fails, the complaint stays registered and the result is available under the admin portal's **Email Management** page for an authorized retry.

The sign-in page also supports password recovery for active accounts. Recovery links use the configured Gmail SMTP service and `APPLICATION_BASE_URL`, expire after 15 minutes, and are single-use. The recovery endpoint returns the same confirmation for matching and non-matching email addresses; requests are throttled per source address and submitted email. Reset passwords follow the account-registration requirements (8–128 characters with uppercase, lowercase, and a number). Keep `MAIL_ENABLED=true`, Gmail App Password credentials, and the public `APPLICATION_BASE_URL` configured to send recovery messages.

Merge these server-side settings into `.env` (do not overwrite existing project settings):

```text
APPLICATION_BASE_URL=https://your-public-smartgram-domain.example
MAIL_SERVER=smtp.gmail.com
MAIL_PORT=587
MAIL_USE_TLS=true
MAIL_USE_SSL=false
MAIL_TIMEOUT=10
MAIL_USERNAME=your-gmail-address
MAIL_PASSWORD=your-google-app-password
MAIL_DEFAULT_SENDER=your-gmail-address
MAIL_ENABLED=true
```

Enable 2-Step Verification on the Gmail account and create a Google App Password for this application; use that app password as `MAIL_PASSWORD`, not the account's normal password. Keep `.env` private and never place credentials in browser code or source control. Configure `APPLICATION_BASE_URL` to the actual public application origin so confirmation emails link to the correct tracking page. SMTP `SENT` means the server accepted the submission; it does not prove recipient delivery or opening. An administrator can retry failed or pending submissions from **Email Management**.

To check DNS and TCP connectivity without authenticating or sending mail, run:

```bash
flask --app app diagnose-gmail-smtp
```

The diagnostic does not resend failed complaint notifications. To send exactly one test email to an address you control, after configuring `.env`, run:

```bash
flask --app app send-test-email you-control@example.com
```

This command requires an explicit recipient and does not create or resend complaint notifications. It reports SMTP acceptance only; it does not confirm delivery.

A TCP timeout indicates outbound connectivity/firewall/DNS issues; use the diagnostic command to distinguish DNS failure from port 587 connectivity. An SMTP authentication failure occurs after the connection and STARTTLS phases: confirm `MAIL_USERNAME` is the full Gmail address, `MAIL_PASSWORD` is a current Google App Password, and `MAIL_DEFAULT_SENDER` belongs to the same account. App Passwords displayed in groups are normalized by removing whitespace. Diagnostic and error messages never include credential values.

### 3. Run Unit Tests
A test suite covering all services, authentication, access control, and API endpoints is provided:
```bash
python -m unittest test_app.py
```
The suite includes complaint ID generation, duplicate reporting and decisions, Gram Panchayat authorization, mocked SMTP responses, email retry behavior, offline API authorization, CSRF, idempotency, attachment access, migration preservation, and conflict tests.

---

## 🏗️ Project Architecture

```
d:\anti\
├── app.py                     # Flask application routes, auth, views & APIs
├── config.py                  # Environment config & upload limits
├── database.py                # SQLite schema, connection lifecycle & public reference data
├── ai_service.py              # AI classification & development suggestions engine
├── notification_service.py    # In-app notifications and notification audit records
├── test_app.py                # Automated unit tests
├── migrations/
│   ├── 001_offline_sync.sql   # Idempotency and secure attachment metadata
│   ├── 002_complaint_email_notifications.sql # Complaint email-submission history
│   └── 003_duplicate_complaint_management.sql # Duplicate reports and review-email history
├── run.py                     # Application launcher
├── requirements.txt           # Python dependencies
├── data/
│   └── karnataka_gram_panchayats.csv # Karnataka LGD Gram Panchayat directory
├── static/
│   ├── css/
│   │   └── style.css          # Responsive design system & micro-interactions
│   ├── js/
│   │   ├── main.js            # General UI helpers, rating interactions
│   │   ├── offline-db.js      # IndexedDB transaction and store helpers
│   │   ├── offline-manager.js # Device identity, status, and logout cleanup
│   │   ├── sync-manager.js    # Retryable complaint/action/photo synchronization
│   │   ├── complaint-offline.js # Offline registration and officer actions
│   │   ├── voice.js           # Web Speech API speech-to-text integration
│   │   └── map.js             # Leaflet.js OpenStreetMap clustering & location picker
│   ├── manifest.json          # PWA install metadata
│   ├── service-worker.js      # Versioned public app-shell cache
│   └── icons/
│       ├── icon-192.png
│       └── icon-512.png
│   └── uploads/               # Grievance & inspection photo attachments
└── templates/
    ├── base.html              # Unified layout, navigation & notification bell
    ├── offline.html           # Generic offline workspace and fallback shell
    ├── index.html             # Public landing page with live KPIs & category portals
    ├── track_public.html      # Public grievance tracking by ID
    ├── map.html               # Public GIS village problem map
    ├── budget.html            # Public budget transparency & Chart.js analytics
    ├── schemes.html           # Government scheme eligibility checker wizard
    ├── health_camps.html      # Health camps directory & token booking
    ├── notifications.html     # User notification center
    ├── auth/
    │   ├── login.html         # Sign-in form
    │   └── register.html      # Citizen registration
    ├── citizen/
    │   ├── dashboard.html     # Citizen home, complaints list & token passes
    │   ├── submit_complaint.html # Multi-category form + voice + map picker + AI
    │   ├── track_complaint.html  # Timeline audit trail, resolution proof & rating
    │   ├── report_duplicate.html # Citizen duplicate-report form
    │   └── feedback.html      # Global website feedback form & personal dashboard
    ├── officer/
    │   ├── dashboard.html     # Officer console scoped to assigned Panchayat
    │   ├── complaints.html    # Filterable complaints table
    │   ├── complaint_detail.html # Action notes, status update & photo proof
    │   ├── duplicate_reports.html # Panchayat-scoped duplicate report queue
    │   ├── duplicate_report_detail.html # Complaint comparison and decision
    │   ├── map.html           # GIS field visit route planning
    │   ├── ai_suggestions.html# AI development proposals & 1-click project conversion
    │   ├── inspections.html   # Civil work quality inspection module
    │   └── schools.html       # School amenities updater
    ├── asha/
    │   ├── base.html          # Dedicated ASHA sidebar layout
    │   ├── dashboard.html     # ASHA KPIs, calendar, and camp overview
    │   ├── health_camps.html  # Create, publish, edit, cancel, complete, and roster camps
    │   ├── profile.html       # Assigned district, taluk, village, and Gram Panchayat
    │   └── reports.html       # Monthly camp and registration reports
    ├── feedback_management.html # Officer/admin feedback dashboard & status updates
    └── admin/
        ├── dashboard.html     # District oversight & Panchayat scorecard
        ├── panchayats.html    # Panchayat registration & demographic management
        ├── officers.html      # Officer provisioning & assignment
        ├── asha_workers.html  # ASHA account provisioning, assignment, and camp monitoring
        ├── projects.html      # Master project sanctions & fund allocations
        └── reports.html       # Analytics summaries, CSV export & notification logs
```
#   S m a r t G r a m A i 
 
 #   f i n a l - s g  
 