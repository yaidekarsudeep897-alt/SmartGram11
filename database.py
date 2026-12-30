import sqlite3
import csv
import os
import re
from config import Config

def get_db():
    conn = sqlite3.connect(Config.DATABASE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _migrate_complaints_for_duplicate_status(conn):
    table = conn.execute("""
        SELECT sql FROM sqlite_master
        WHERE type = 'table' AND name = 'complaints'
    """).fetchone()
    if not table:
        raise RuntimeError('The complaints table must exist before duplicate migration.')

    column_order = (
        'id', 'tracking_id', 'citizen_id', 'panchayat_id', 'category',
        'subcategory', 'title', 'description', 'voice_recorded', 'status',
        'urgency', 'ai_predicted_category', 'ai_confidence',
        'ai_priority_score', 'ai_summary', 'location_address', 'latitude',
        'longitude', 'photo_url', 'resolution_notes', 'resolution_photo_url',
        'officer_action_notes', 'assigned_officer_id', 'citizen_rating',
        'citizen_feedback', 'created_at', 'updated_at', 'submitter_name',
        'submitter_phone', 'submitter_email', 'registration_number',
        'duplicate_of_complaint_id', 'duplicate_reviewed_by',
        'duplicate_reviewed_at', 'duplicate_reason', 'workflow_status',
    )
    existing_columns = {
        row['name'] for row in conn.execute("PRAGMA table_info(complaints)")
    }
    table_sql = (table['sql'] or '').lower()
    if (
        'duplicate_of_complaint_id' in existing_columns
        and "'duplicate'" in table_sql
        and "'school problems'" not in table_sql
        and "'health problems'" in table_sql
    ):
        return

    unexpected_columns = existing_columns - set(column_order)
    if unexpected_columns:
        raise RuntimeError(
            'Duplicate migration stopped because the complaints table has '
            f'unrecognized columns: {", ".join(sorted(unexpected_columns))}.'
        )

    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise sqlite3.IntegrityError(
            'Duplicate migration stopped because existing foreign-key violations were found.'
        )

    indexes = [
        row['sql'] for row in conn.execute("""
            SELECT sql FROM sqlite_master
            WHERE type = 'index' AND tbl_name = 'complaints' AND sql IS NOT NULL
            ORDER BY name
        """)
    ]
    triggers = [
        row['sql'] for row in conn.execute("""
            SELECT sql FROM sqlite_master
            WHERE type = 'trigger' AND tbl_name = 'complaints' AND sql IS NOT NULL
            ORDER BY name
        """)
    ]

    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Preserve retired School Problem complaint records as ordinary village
        # complaints before rebuilding the category constraint.
        if 'ai_predicted_category' in existing_columns:
            conn.execute("""
                UPDATE complaints
                SET category = 'Village Problems',
                    subcategory = 'Other Village Problems',
                    ai_predicted_category = CASE
                        WHEN ai_predicted_category = 'School Problems'
                        THEN 'Village Problems'
                        ELSE ai_predicted_category
                    END
                WHERE category = 'School Problems'
            """)
        else:
            conn.execute("""
                UPDATE complaints
                SET category = 'Village Problems',
                    subcategory = 'Other Village Problems'
                WHERE category = 'School Problems'
            """)
        conn.execute("""
            CREATE TABLE complaints_duplicate_migration (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tracking_id TEXT UNIQUE NOT NULL,
                citizen_id INTEGER NOT NULL,
                panchayat_id INTEGER NOT NULL,
                category TEXT NOT NULL CHECK(category IN ('Village Problems', 'Health Problems')),
                subcategory TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                voice_recorded INTEGER DEFAULT 0,
                status TEXT DEFAULT 'Pending'
                    CHECK(status IN ('Pending', 'Assigned', 'In Progress', 'Resolved', 'Rejected', 'DUPLICATE')),
                urgency TEXT DEFAULT 'Medium' CHECK(urgency IN ('Low', 'Medium', 'High', 'Critical')),
                ai_predicted_category TEXT,
                ai_confidence REAL,
                ai_priority_score INTEGER,
                ai_summary TEXT,
                location_address TEXT,
                latitude REAL,
                longitude REAL,
                photo_url TEXT,
                resolution_notes TEXT,
                resolution_photo_url TEXT,
                officer_action_notes TEXT,
                assigned_officer_id INTEGER,
                citizen_rating INTEGER,
                citizen_feedback TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                submitter_name TEXT,
                submitter_phone TEXT,
                submitter_email TEXT,
                registration_number TEXT,
                duplicate_of_complaint_id INTEGER,
                duplicate_reviewed_by INTEGER,
                duplicate_reviewed_at TIMESTAMP,
                duplicate_reason TEXT,
                workflow_status TEXT,
                CHECK(duplicate_of_complaint_id IS NULL OR duplicate_of_complaint_id != id),
                FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
                FOREIGN KEY (assigned_officer_id) REFERENCES users(id) ON DELETE SET NULL,
                FOREIGN KEY (duplicate_of_complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
                FOREIGN KEY (duplicate_reviewed_by) REFERENCES users(id) ON DELETE SET NULL
            )
        """)

        copy_columns = [column for column in column_order if column in existing_columns]
        column_list = ', '.join(f'"{column}"' for column in copy_columns)
        conn.execute(f"""
            INSERT INTO complaints_duplicate_migration ({column_list})
            SELECT {column_list} FROM complaints
        """)
        original_count = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]
        migrated_count = conn.execute(
            "SELECT COUNT(*) FROM complaints_duplicate_migration"
        ).fetchone()[0]
        if original_count != migrated_count:
            raise sqlite3.IntegrityError(
                'Duplicate migration stopped because complaint row counts did not match.'
            )

        conn.execute("DROP TABLE complaints")
        conn.execute("""
            ALTER TABLE complaints_duplicate_migration RENAME TO complaints
        """)
        for index_sql in indexes:
            conn.execute(index_sql)
        for trigger_sql in triggers:
            conn.execute(trigger_sql)

        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                'Duplicate migration produced foreign-key violations.'
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")




def _migrate_government_schemes(conn):
    existing_columns = {
        row['name'] for row in conn.execute("PRAGMA table_info(government_schemes)")
    }
    columns = (
        ("panchayat_id", "INTEGER REFERENCES panchayats(id) ON DELETE CASCADE"),
        ("created_by_officer_id", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
        ("is_published", "INTEGER NOT NULL DEFAULT 1 CHECK(is_published IN (0, 1))"),
        ("created_at", "TIMESTAMP"),
        ("updated_at", "TIMESTAMP"),
        ("official_url", "TEXT"),
        ("official_url_label", "TEXT"),
        ("eligibility_criteria_text", "TEXT"),
        ("poster_filename", "TEXT"),
        ("poster_url", "TEXT"),
        ("document_filename", "TEXT"),
        ("document_url", "TEXT"),
    )
    for column_name, column_definition in columns:
        if column_name not in existing_columns:
            conn.execute(
                f"ALTER TABLE government_schemes ADD COLUMN {column_name} {column_definition}"
            )
    conn.execute("""
        UPDATE government_schemes
        SET created_at = COALESCE(created_at, CURRENT_TIMESTAMP),
            updated_at = COALESCE(updated_at, CURRENT_TIMESTAMP)
    """)


def _retire_community_module_tables(conn):
    """Remove only the retired module tables from existing installations.

    The drop order follows the foreign-key dependencies and does not touch any
    shared SmartGram tables or historical migration files.
    """
    for table_name in (
        'midday_meal_logs',
        'health_camp_registrations',
        'health_camps',
        'schools',
    ):
        conn.execute(f'DROP TABLE IF EXISTS {table_name}')


def _migrate_website_feedback_categories(conn):
    table = conn.execute("""
        SELECT sql FROM sqlite_master
        WHERE type = 'table' AND name = 'website_feedback'
    """).fetchone()
    if not table:
        raise RuntimeError('The website_feedback table must exist before its module migration.')

    table_sql = (table['sql'] or '').lower()
    if "'schools'" not in table_sql and "'health camps'" not in table_sql:
        return

    columns = (
        'id', 'citizen_id', 'selected_module', 'overall_rating',
        'ease_of_use_rating', 'service_satisfaction_rating',
        'feedback_category', 'subject', 'detailed_feedback',
        'attachment_filename', 'attachment_url', 'status',
        'updated_by_user_id', 'created_at', 'updated_at',
    )
    existing_columns = {
        row['name'] for row in conn.execute("PRAGMA table_info(website_feedback)")
    }
    unexpected_columns = existing_columns - set(columns)
    if unexpected_columns:
        raise RuntimeError(
            'Website feedback module migration stopped because the table has '
            f'unrecognized columns: {", ".join(sorted(unexpected_columns))}.'
        )

    indexes = [
        row['sql'] for row in conn.execute("""
            SELECT sql FROM sqlite_master
            WHERE type = 'index' AND tbl_name = 'website_feedback' AND sql IS NOT NULL
            ORDER BY name
        """)
    ]
    triggers = [
        row['sql'] for row in conn.execute("""
            SELECT sql FROM sqlite_master
            WHERE type = 'trigger' AND tbl_name = 'website_feedback' AND sql IS NOT NULL
            ORDER BY name
        """)
    ]

    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE website_feedback_modules_migration (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                citizen_id INTEGER NOT NULL,
                selected_module TEXT NOT NULL CHECK(selected_module IN (
                    'Overall Website', 'Village Problems', 'Government Schemes',
                    'Budget Transparency', 'Development Work', 'Other'
                )),
                overall_rating INTEGER NOT NULL CHECK(overall_rating BETWEEN 1 AND 5),
                ease_of_use_rating INTEGER NOT NULL CHECK(ease_of_use_rating BETWEEN 1 AND 5),
                service_satisfaction_rating INTEGER NOT NULL CHECK(service_satisfaction_rating BETWEEN 1 AND 5),
                feedback_category TEXT NOT NULL CHECK(feedback_category IN (
                    'Suggestion', 'Website Issue', 'Service Improvement', 'General Feedback'
                )),
                subject TEXT NOT NULL,
                detailed_feedback TEXT NOT NULL,
                attachment_filename TEXT,
                attachment_url TEXT,
                status TEXT NOT NULL DEFAULT 'Pending'
                    CHECK(status IN ('Pending', 'Under Review', 'Resolved')),
                updated_by_user_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (updated_by_user_id) REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        column_list = ', '.join(f'"{column}"' for column in columns if column in existing_columns)
        select_columns = ', '.join(
            "CASE WHEN selected_module IN ('Schools', 'Health Camps') "
            "THEN 'Overall Website' ELSE selected_module END AS selected_module"
            if column == 'selected_module' else column
            for column in columns if column in existing_columns
        )
        conn.execute(f"""
            INSERT INTO website_feedback_modules_migration ({column_list})
            SELECT {select_columns} FROM website_feedback
        """)
        original_count = conn.execute("SELECT COUNT(*) FROM website_feedback").fetchone()[0]
        migrated_count = conn.execute(
            "SELECT COUNT(*) FROM website_feedback_modules_migration"
        ).fetchone()[0]
        if original_count != migrated_count:
            raise sqlite3.IntegrityError(
                'Website feedback migration stopped because row counts did not match.'
            )

        conn.execute("DROP TABLE website_feedback")
        conn.execute("""
            ALTER TABLE website_feedback_modules_migration RENAME TO website_feedback
        """)
        for index_sql in indexes:
            conn.execute(index_sql)
        for trigger_sql in triggers:
            conn.execute(trigger_sql)

        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                'Website feedback migration produced foreign-key violations.'
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_users_for_asha_role(conn):
    table = conn.execute("""
        SELECT sql FROM sqlite_master
        WHERE type = 'table' AND name = 'users'
    """).fetchone()
    if not table:
        raise RuntimeError('The users table must exist before ASHA role migration.')
    if "'asha_worker'" in (table['sql'] or '').lower():
        return

    existing_columns = {
        row['name'] for row in conn.execute("PRAGMA table_info(users)")
    }
    required_columns = {
        'id', 'name', 'email', 'password_hash', 'role', 'phone', 'panchayat_id',
        'address', 'created_at', 'village_name', 'residential_address',
        'account_status', 'state_id', 'district_id', 'taluk_id',
        'gram_panchayat_id',
    }
    optional_columns = {'phone_verified_at', 'sms_consent_at'}
    unsupported_columns = existing_columns - required_columns - optional_columns
    if unsupported_columns:
        raise RuntimeError(
            'ASHA role migration stopped because the users table has '
            f'unrecognized columns: {", ".join(sorted(unsupported_columns))}.'
        )
    missing_columns = required_columns - existing_columns
    if missing_columns:
        raise RuntimeError(
            'ASHA role migration stopped because required users columns are missing: '
            f'{", ".join(sorted(missing_columns))}.'
        )

    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE users_asha_migration (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN (
                    'citizen', 'officer', 'admin', 'asha_worker'
                )),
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
                phone_verified_at TEXT,
                sms_consent_at TEXT,
                FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE SET NULL
            )
        """)
        copy_columns = [
            column for column in (
                'id', 'name', 'email', 'password_hash', 'role', 'phone',
                'panchayat_id', 'address', 'created_at', 'village_name',
                'residential_address', 'account_status', 'state_id',
                'district_id', 'taluk_id', 'gram_panchayat_id',
                'phone_verified_at', 'sms_consent_at',
            )
            if column in existing_columns
        ]
        column_list = ', '.join(f'"{column}"' for column in copy_columns)
        conn.execute(
            f'INSERT INTO users_asha_migration ({column_list}) '
            f'Select {column_list} FROM users'
        )
        conn.execute("DROP TABLE users")
        conn.execute("ALTER TABLE users_asha_migration RENAME TO users")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_users_for_district_officer_role(conn):
    """Expand the users role constraint without losing existing accounts.

    Older installations modelled district accountability as an ``officer``
    account plus ``is_district_officer``.  District Officers are now a real,
    separate role.  Rebuild the constrained SQLite table once, preserve every
    existing column and convert legacy flagged accounts to the new role.
    """
    table = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'"
    ).fetchone()
    if not table or "'district_officer'" in (table['sql'] or '').lower():
        if table:
            conn.execute("ALTER TABLE users ADD COLUMN designation TEXT") if not any(
                row['name'] == 'designation' for row in conn.execute('PRAGMA table_info(users)')
            ) else None
        return

    existing_columns = {row['name'] for row in conn.execute('PRAGMA table_info(users)')}
    required_columns = {
        'id', 'name', 'email', 'password_hash', 'role', 'phone', 'panchayat_id',
        'address', 'created_at', 'village_name', 'residential_address',
        'account_status', 'state_id', 'district_id', 'taluk_id',
        'gram_panchayat_id', 'google_sub', 'auth_provider', 'avatar_url',
        'email_verified', 'can_verify_bills', 'is_district_officer',
        'district_officer_district_id', 'preferred_language',
    }
    missing_columns = required_columns - existing_columns
    if missing_columns:
        raise RuntimeError(
            'District Officer role migration stopped because users is missing: '
            f'{", ".join(sorted(missing_columns))}.'
        )

    conn.commit()
    conn.execute('PRAGMA foreign_keys = OFF')
    try:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute("""
            CREATE TABLE users_district_officer_migration (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN (
                    'citizen', 'officer', 'admin', 'asha_worker', 'district_officer'
                )),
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
                google_sub TEXT,
                auth_provider TEXT NOT NULL DEFAULT 'local',
                avatar_url TEXT,
                email_verified INTEGER NOT NULL DEFAULT 1,
                can_verify_bills INTEGER NOT NULL DEFAULT 0,
                is_district_officer INTEGER NOT NULL DEFAULT 0,
                district_officer_district_id TEXT,
                preferred_language TEXT NOT NULL DEFAULT 'en',
                designation TEXT,
                FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE SET NULL
            )
        """)
        copy_columns = [
            'id', 'name', 'email', 'password_hash', 'role', 'phone', 'panchayat_id',
            'address', 'created_at', 'village_name', 'residential_address',
            'account_status', 'state_id', 'district_id', 'taluk_id',
            'gram_panchayat_id', 'google_sub', 'auth_provider', 'avatar_url',
            'email_verified', 'can_verify_bills', 'is_district_officer',
            'district_officer_district_id', 'preferred_language',
        ]
        columns = ', '.join(f'"{column}"' for column in copy_columns)
        conn.execute(
            f'INSERT INTO users_district_officer_migration ({columns}) '
            f'SELECT {columns} FROM users'
        )
        conn.execute("""
            UPDATE users_district_officer_migration
            SET role = 'district_officer'
            WHERE role = 'officer' AND is_district_officer = 1
        """)
        conn.execute('DROP TABLE users')
        conn.execute('ALTER TABLE users_district_officer_migration RENAME TO users')
        conn.execute('CREATE UNIQUE INDEX idx_users_google_sub ON users(google_sub) WHERE google_sub IS NOT NULL')
        conn.execute('CREATE INDEX idx_users_panchayat_role ON users(panchayat_id, role)')
        conn.execute('CREATE INDEX idx_users_role_district ON users(role, district_officer_district_id)')
        conn.execute('COMMIT')
    except Exception:
        conn.execute('ROLLBACK')
        raise
    finally:
        conn.execute('PRAGMA foreign_keys = ON')



def init_db():
    conn = get_db()
    cursor = conn.cursor()

    # 1. Panchayats
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS panchayats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        code TEXT UNIQUE NOT NULL,
        block TEXT NOT NULL,
        district TEXT NOT NULL,
        state TEXT NOT NULL,
        population INTEGER DEFAULT 0,
        total_budget REAL DEFAULT 0.0,
        allocated_budget REAL DEFAULT 0.0,
        spent_budget REAL DEFAULT 0.0,
        latitude REAL,
        longitude REAL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS states (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        code TEXT,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS districts (
        id TEXT PRIMARY KEY,
        state_id TEXT NOT NULL,
        name TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(state_id, name),
        FOREIGN KEY (state_id) REFERENCES states(id) ON DELETE CASCADE
    )
    ''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS taluks (
        id TEXT PRIMARY KEY,
        district_id TEXT NOT NULL,
        name TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(district_id, name),
        FOREIGN KEY (district_id) REFERENCES districts(id) ON DELETE CASCADE
    )
    ''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS gram_panchayats (
        id TEXT PRIMARY KEY,
        taluk_id TEXT NOT NULL,
        name TEXT NOT NULL,
        lgd_code TEXT NOT NULL UNIQUE,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(taluk_id, name),
        FOREIGN KEY (taluk_id) REFERENCES taluks(id) ON DELETE CASCADE
    )
    ''')

    # 2. Users (Citizen, Officer, Admin, ASHA Worker)
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('citizen', 'officer', 'admin', 'asha_worker')),
        phone TEXT,
        panchayat_id INTEGER,
        address TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE SET NULL
    )
    ''')

    existing_user_columns = {
        row['name'] for row in cursor.execute("PRAGMA table_info(users)")
    }
    for column_sql in (
        "ALTER TABLE users ADD COLUMN village_name TEXT",
        "ALTER TABLE users ADD COLUMN residential_address TEXT",
        "ALTER TABLE users ADD COLUMN account_status TEXT NOT NULL DEFAULT 'active'",
        "ALTER TABLE users ADD COLUMN state_id TEXT",
        "ALTER TABLE users ADD COLUMN district_id TEXT",
        "ALTER TABLE users ADD COLUMN taluk_id TEXT",
        "ALTER TABLE users ADD COLUMN gram_panchayat_id TEXT",
        "ALTER TABLE users ADD COLUMN google_sub TEXT",
        "ALTER TABLE users ADD COLUMN auth_provider TEXT NOT NULL DEFAULT 'local'",
        "ALTER TABLE users ADD COLUMN avatar_url TEXT",
        "ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE users ADD COLUMN can_verify_bills INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN is_district_officer INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN district_officer_district_id TEXT",
        "ALTER TABLE users ADD COLUMN preferred_language TEXT NOT NULL DEFAULT 'en'",
    ):
        column_name = column_sql.split(' ADD COLUMN ', 1)[1].split(' ', 1)[0]
        if column_name not in existing_user_columns:
            cursor.execute(column_sql)

    # Accounts that predate email OTP verification are trusted legacy accounts.
    # New citizen accounts are inserted only by the verified-registration flow.
    cursor.execute("""
        UPDATE users
        SET email_verified = 1
        WHERE account_status = 'active' AND email_verified = 0
    """)

    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_sub
        ON users(google_sub)
        WHERE google_sub IS NOT NULL
    """)

    # 3. Complaints
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS complaints (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tracking_id TEXT UNIQUE NOT NULL,
        citizen_id INTEGER NOT NULL,
        panchayat_id INTEGER NOT NULL,
        category TEXT NOT NULL CHECK(category IN ('Village Problems', 'Health Problems')),
        subcategory TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        voice_recorded INTEGER DEFAULT 0,
        status TEXT DEFAULT 'Pending' CHECK(status IN ('Pending', 'Assigned', 'In Progress', 'Resolved', 'Rejected', 'DUPLICATE')),
        urgency TEXT DEFAULT 'Medium' CHECK(urgency IN ('Low', 'Medium', 'High', 'Critical')),
        ai_predicted_category TEXT,
        ai_confidence REAL,
        ai_priority_score INTEGER,
        ai_summary TEXT,
        location_address TEXT,
        latitude REAL,
        longitude REAL,
        photo_url TEXT,
        resolution_notes TEXT,
        resolution_photo_url TEXT,
        officer_action_notes TEXT,
        assigned_officer_id INTEGER,
        citizen_rating INTEGER,
        citizen_feedback TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        submitter_name TEXT,
        submitter_phone TEXT,
        submitter_email TEXT,
        registration_number TEXT,
        duplicate_of_complaint_id INTEGER,
        duplicate_reviewed_by INTEGER,
        duplicate_reviewed_at TIMESTAMP,
        duplicate_reason TEXT,
        workflow_status TEXT,
        CHECK(duplicate_of_complaint_id IS NULL OR duplicate_of_complaint_id != id),
        FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
        FOREIGN KEY (assigned_officer_id) REFERENCES users(id) ON DELETE SET NULL,
        FOREIGN KEY (duplicate_of_complaint_id) REFERENCES complaints(id) ON DELETE RESTRICT,
        FOREIGN KEY (duplicate_reviewed_by) REFERENCES users(id) ON DELETE SET NULL
    )
    ''')
    existing_complaint_columns = {
        row['name'] for row in cursor.execute("PRAGMA table_info(complaints)")
    }
    for column_sql in (
        "ALTER TABLE complaints ADD COLUMN submitter_name TEXT",
        "ALTER TABLE complaints ADD COLUMN submitter_phone TEXT",
        "ALTER TABLE complaints ADD COLUMN submitter_email TEXT",
        "ALTER TABLE complaints ADD COLUMN registration_number TEXT",
    ):
        column_name = column_sql.split(' ADD COLUMN ', 1)[1].split(' ', 1)[0]
        if column_name not in existing_complaint_columns:
            cursor.execute(column_sql)

    if 'workflow_status' not in existing_complaint_columns:
        cursor.execute("ALTER TABLE complaints ADD COLUMN workflow_status TEXT")

    existing_numbers = cursor.execute("""
        SELECT c.id, c.registration_number, p.district
        FROM complaints c
        JOIN panchayats p ON p.id = c.panchayat_id
        WHERE c.registration_number IS NOT NULL
    """).fetchall()
    district_sequences = {}
    for row in existing_numbers:
        district_code = re.sub(r'[^A-Za-z0-9]', '', row['district']).upper()[:3] or 'UNK'
        try:
            sequence = int(row['registration_number'].rsplit('-', 1)[-1])
        except (ValueError, IndexError):
            continue
        district_sequences[district_code] = max(district_sequences.get(district_code, 0), sequence)

    complaints_without_registration = cursor.execute("""
        SELECT c.id, p.district
        FROM complaints c
        JOIN panchayats p ON p.id = c.panchayat_id
        WHERE c.registration_number IS NULL
        ORDER BY c.id
    """).fetchall()
    for row in complaints_without_registration:
        district_code = re.sub(r'[^A-Za-z0-9]', '', row['district']).upper()[:3] or 'UNK'
        district_sequences[district_code] = district_sequences.get(district_code, 0) + 1
        cursor.execute(
            "UPDATE complaints SET registration_number = ? WHERE id = ?",
            (f"KA-{district_code}-{district_sequences[district_code]:06d}", row['id'])
        )
    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_complaints_registration_number
        ON complaints(registration_number)
        WHERE registration_number IS NOT NULL
    """)

    # 4. Complaint Action Logs
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS complaint_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        complaint_id INTEGER NOT NULL,
        action_by_user_id INTEGER NOT NULL,
        old_status TEXT,
        new_status TEXT,
        notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (complaint_id) REFERENCES complaints(id) ON DELETE CASCADE,
        FOREIGN KEY (action_by_user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    ''')

    # 5. Development Projects & Budget Transparency
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS development_projects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        panchayat_id INTEGER NOT NULL,
        project_name TEXT NOT NULL,
        category TEXT NOT NULL,
        description TEXT,
        sanctioned_amount REAL NOT NULL,
        expenditure_amount REAL DEFAULT 0.0,
        contractor_name TEXT,
        start_date DATE,
        target_date DATE,
        progress_percent INTEGER DEFAULT 0,
        status TEXT DEFAULT 'Ongoing' CHECK(status IN ('Proposed', 'Approved', 'Ongoing', 'Completed', 'Halted')),
        latitude REAL,
        longitude REAL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE
    )
    ''')

    # 6. Quality Inspections
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS inspections (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        officer_id INTEGER NOT NULL,
        inspection_date DATE NOT NULL,
        stage TEXT NOT NULL,
        quality_score INTEGER NOT NULL CHECK(quality_score BETWEEN 1 AND 5),
        remarks TEXT NOT NULL,
        photo_url TEXT,
        action_required TEXT,
        is_approved INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (project_id) REFERENCES development_projects(id) ON DELETE CASCADE,
        FOREIGN KEY (officer_id) REFERENCES users(id) ON DELETE CASCADE
    )
    ''')

    # 7. Citizen Inspection Feedback
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS citizen_inspections_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        citizen_id INTEGER NOT NULL,
        rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
        comment TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (project_id) REFERENCES development_projects(id) ON DELETE CASCADE,
        FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE CASCADE
    )
    ''')

    # 8. Government Schemes
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS government_schemes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scheme_name TEXT NOT NULL,
        ministry TEXT NOT NULL,
        category TEXT NOT NULL,
        description TEXT NOT NULL,
        benefits TEXT NOT NULL,
        eligibility_criteria_json TEXT NOT NULL,
        documents_required TEXT NOT NULL,
        apply_url_or_guidance TEXT NOT NULL,
        panchayat_id INTEGER,
        created_by_officer_id INTEGER,
        is_published INTEGER NOT NULL DEFAULT 1 CHECK(is_published IN (0, 1)),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        official_url TEXT,
        official_url_label TEXT,
        eligibility_criteria_text TEXT,
        poster_filename TEXT,
        poster_url TEXT,
        document_filename TEXT,
        document_url TEXT,
        FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
        FOREIGN KEY (created_by_officer_id) REFERENCES users(id) ON DELETE SET NULL
    )
    ''')

    # 12b. Officer-managed budget records
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS budget_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        panchayat_id INTEGER NOT NULL,
        created_by_officer_id INTEGER NOT NULL,
        financial_year TEXT NOT NULL,
        project_name TEXT NOT NULL,
        description TEXT NOT NULL,
        category TEXT NOT NULL,
        allocated_amount REAL NOT NULL CHECK(allocated_amount >= 0),
        expenditure_amount REAL NOT NULL DEFAULT 0 CHECK(expenditure_amount >= 0),
        remaining_balance REAL NOT NULL,
        is_published INTEGER NOT NULL DEFAULT 0 CHECK(is_published IN (0, 1)),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
        FOREIGN KEY (created_by_officer_id) REFERENCES users(id) ON DELETE CASCADE
    )
    ''')

    cursor.execute('''
    CREATE TABLE IF NOT EXISTS budget_documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        budget_record_id INTEGER NOT NULL,
        original_filename TEXT NOT NULL,
        stored_filename TEXT NOT NULL UNIQUE,
        content_type TEXT NOT NULL,
        file_size INTEGER NOT NULL CHECK(file_size > 0),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (budget_record_id) REFERENCES budget_records(id) ON DELETE CASCADE
    )
    ''')

    # 13. AI Development Suggestions
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS ai_development_suggestions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        panchayat_id INTEGER NOT NULL,
        suggestion_title TEXT NOT NULL,
        sector TEXT NOT NULL,
        rationale TEXT NOT NULL,
        suggested_action TEXT NOT NULL,
        estimated_budget REAL NOT NULL,
        priority_score INTEGER NOT NULL,
        status TEXT DEFAULT 'Pending' CHECK(status IN ('Pending', 'Approved', 'Rejected', 'Converted to Project')),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE
    )
    ''')

    # 14. Notifications
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        link TEXT,
        is_read INTEGER DEFAULT 0,
        notification_type TEXT DEFAULT 'info',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    ''')
    existing_notification_columns = {
        row['name'] for row in cursor.execute("PRAGMA table_info(notifications)")
    }
    for column_sql in (
        "ALTER TABLE notifications ADD COLUMN recipient_role TEXT",
        "ALTER TABLE notifications ADD COLUMN related_record_id TEXT",
        "ALTER TABLE notifications ADD COLUMN related_record_type TEXT",
        "ALTER TABLE notifications ADD COLUMN event_key TEXT",
    ):
        column_name = column_sql.split(' ADD COLUMN ', 1)[1].split(' ', 1)[0]
        if column_name not in existing_notification_columns:
            cursor.execute(column_sql)

    # 15. Global Website Feedback
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS website_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        citizen_id INTEGER NOT NULL,
        selected_module TEXT NOT NULL
            CHECK(selected_module IN (
                'Overall Website', 'Village Problems',
                'Government Schemes', 'Budget Transparency', 'Development Work', 'Other'
            )),
        overall_rating INTEGER NOT NULL CHECK(overall_rating BETWEEN 1 AND 5),
        ease_of_use_rating INTEGER NOT NULL CHECK(ease_of_use_rating BETWEEN 1 AND 5),
        service_satisfaction_rating INTEGER NOT NULL CHECK(service_satisfaction_rating BETWEEN 1 AND 5),
        feedback_category TEXT NOT NULL
            CHECK(feedback_category IN (
                'Suggestion', 'Website Issue', 'Service Improvement', 'General Feedback'
            )),
        subject TEXT NOT NULL,
        detailed_feedback TEXT NOT NULL,
        attachment_filename TEXT,
        attachment_url TEXT,
        status TEXT NOT NULL DEFAULT 'Pending'
            CHECK(status IN ('Pending', 'Under Review', 'Resolved')),
        updated_by_user_id INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (citizen_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (updated_by_user_id) REFERENCES users(id) ON DELETE SET NULL
    )
    ''')

    # 16. Shared notification audit log
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS notification_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        recipient TEXT NOT NULL,
        channel TEXT NOT NULL,
        subject TEXT,
        body TEXT NOT NULL,
        status TEXT DEFAULT 'Delivered',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')

    # 16. SmartGram Digital Household Accounts
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS households (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        household_number TEXT UNIQUE NOT NULL,
        panchayat_id INTEGER NOT NULL,
        head_user_id INTEGER NOT NULL,
        ration_card_number TEXT,
        address TEXT NOT NULL,
        ward_number TEXT,
        verification_status TEXT DEFAULT 'Pending' CHECK(verification_status IN ('Pending', 'Verified', 'Rejected')),
        verified_by_officer_id INTEGER,
        verified_at TIMESTAMP,
        verification_notes TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (panchayat_id) REFERENCES panchayats(id) ON DELETE CASCADE,
        FOREIGN KEY (head_user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (verified_by_officer_id) REFERENCES users(id) ON DELETE SET NULL
    )
    ''')

    # 17. Household Family Members
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS family_members (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        household_id INTEGER NOT NULL,
        user_id INTEGER,
        full_name TEXT NOT NULL,
        relationship_to_head TEXT NOT NULL,
        date_of_birth DATE NOT NULL,
        gender TEXT NOT NULL,
        govt_id_type TEXT NOT NULL,
        govt_id_masked TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (household_id) REFERENCES households(id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
    )
    ''')

    _migrate_users_for_asha_role(conn)
    _migrate_users_for_district_officer_role(conn)
    _migrate_government_schemes(conn)
    _retire_community_module_tables(conn)
    _migrate_website_feedback_categories(conn)

    # Performance & Lookup Indexes
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_complaints_panchayat_status ON complaints(panchayat_id, status)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_complaints_citizen ON complaints(citizen_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_projects_panchayat ON development_projects(panchayat_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_users_panchayat_role ON users(panchayat_id, role)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_users_role_district ON users(role, district_officer_district_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_households_panchayat ON households(panchayat_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_households_head ON households(head_user_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_family_members_household ON family_members(household_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_districts_state ON districts(state_id, active)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_taluks_district ON taluks(district_id, active)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_gram_panchayats_taluk ON gram_panchayats(taluk_id, active)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_budget_records_panchayat_published ON budget_records(panchayat_id, is_published, financial_year)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_budget_documents_record ON budget_documents(budget_record_id)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_schemes_panchayat_published ON government_schemes(panchayat_id, is_published, category)')
    _migrate_complaints_for_duplicate_status(conn)

    migrations_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'migrations')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS schema_migrations (
            migration_name TEXT PRIMARY KEY,
            applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    for migration_name in (
        '001_offline_sync.sql',
        '002_complaint_email_notifications.sql',
        '003_duplicate_complaint_management.sql',
        '005_officer_budget_scheme_management.sql',
        '006_complaint_deletion_audit.sql',
        '007_complaint_image_analysis.sql',
        '008_complaint_image_analysis_claims.sql',
        '009_password_recovery.sql',
        '010_google_oauth.sql',
        '011_registration_email_otp.sql',
        '012_budget_bill_verification.sql',
        '013_complaint_accountability.sql',
        '015_central_email_notifications.sql',
        '016_scheme_applications.sql',
        '017_complaint_video_evidence.sql',
        '018_rejected_bill_resubmission.sql',
        '019_budget_bill_document_versions.sql',
        '020_enhanced_notifications.sql',
        '021_bilingual_language_preference.sql',
        '022_portal_notices_and_policies.sql',
        '024_password_reset_email_otp.sql',
        '025_login_email_otp.sql',
        '026_accountability_enhancements.sql',
    ):
        migration_path = os.path.join(migrations_dir, migration_name)
        with open(migration_path, encoding='utf-8') as migration_file:
            conn.executescript(migration_file.read())

    # Extend repair_evidence with before/after video & total estimated cost.
    repair_evidence_columns = {
        row['name'] for row in cursor.execute('PRAGMA table_info(repair_evidence)')
    }
    for column_sql in (
        "ALTER TABLE repair_evidence ADD COLUMN before_video_filename TEXT",
        "ALTER TABLE repair_evidence ADD COLUMN before_video_content_type TEXT",
        "ALTER TABLE repair_evidence ADD COLUMN after_video_filename TEXT",
        "ALTER TABLE repair_evidence ADD COLUMN after_video_content_type TEXT",
        "ALTER TABLE repair_evidence ADD COLUMN total_estimated_cost REAL NOT NULL DEFAULT 0",
    ):
        column_name = column_sql.split(' ADD COLUMN ', 1)[1].split(' ', 1)[0]
        if column_name not in repair_evidence_columns:
            cursor.execute(column_sql)

    # Extend complaint_escalations with structured reason, explanation, evidence & findings.
    escalation_columns = {
        row['name'] for row in cursor.execute('PRAGMA table_info(complaint_escalations)')
    }
    for column_sql in (
        "ALTER TABLE complaint_escalations ADD COLUMN reason_category TEXT",
        "ALTER TABLE complaint_escalations ADD COLUMN detailed_explanation TEXT",
        "ALTER TABLE complaint_escalations ADD COLUMN evidence_photo_filename TEXT",
        "ALTER TABLE complaint_escalations ADD COLUMN evidence_photo_content_type TEXT",
        "ALTER TABLE complaint_escalations ADD COLUMN evidence_video_filename TEXT",
        "ALTER TABLE complaint_escalations ADD COLUMN evidence_video_content_type TEXT",
        "ALTER TABLE complaint_escalations ADD COLUMN investigation_findings TEXT",
    ):
        column_name = column_sql.split(' ADD COLUMN ', 1)[1].split(' ', 1)[0]
        if column_name not in escalation_columns:
            cursor.execute(column_sql)

    # Extend the budget bill ledger without rebuilding existing installations.
    bill_columns = {
        row['name'] for row in cursor.execute('PRAGMA table_info(budget_bill_submissions)')
    }
    for column_sql in (
        "ALTER TABLE budget_bill_submissions ADD COLUMN receipt_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN receipt_stored_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN receipt_content_type TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN vendor_invoice_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN vendor_invoice_stored_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN vendor_invoice_content_type TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN bank_payment_proof_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN bank_payment_proof_stored_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN bank_payment_proof_content_type TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN cash_payment_voucher_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN cash_payment_voucher_stored_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN cash_payment_voucher_content_type TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN ai_analysis_results TEXT NOT NULL DEFAULT '{}'",
        "ALTER TABLE budget_bill_submissions ADD COLUMN ai_analysis_status TEXT NOT NULL DEFAULT 'local'",
        "ALTER TABLE budget_bill_submissions ADD COLUMN ai_confidence REAL NOT NULL DEFAULT 0",
        "ALTER TABLE budget_bill_submissions ADD COLUMN ai_analyzed_at TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN ai_model_name TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN verification_checklist TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN resubmission_count INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE budget_bill_submissions ADD COLUMN correction_remarks TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN previous_rejection_reason TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN previous_rejected_at TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE budget_bill_submissions ADD COLUMN deleted_at TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN deleted_by_officer_id INTEGER",
        "ALTER TABLE budget_bill_submissions ADD COLUMN supporting_video_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN supporting_video_stored_filename TEXT",
        "ALTER TABLE budget_bill_submissions ADD COLUMN supporting_video_content_type TEXT",
    ):
        column_name = column_sql.split(' ADD COLUMN ', 1)[1].split(' ', 1)[0]
        if column_name not in bill_columns:
            cursor.execute(column_sql)

    audit_columns = {
        row['name'] for row in cursor.execute('PRAGMA table_info(budget_bill_verification_audit)')
    }
    if 'ai_analysis_result' not in audit_columns:
        cursor.execute('ALTER TABLE budget_bill_verification_audit ADD COLUMN ai_analysis_result TEXT')

    conn.commit()
    conn.close()

def import_karnataka_panchayats(conn):
    project_dir = os.path.dirname(os.path.abspath(__file__))
    csv_path = os.path.join(project_dir, 'data', 'karnataka_gram_panchayats.csv')
    with open(csv_path, encoding='utf-8-sig', newline='') as csv_file:
        reader = csv.DictReader(csv_file)
        required_columns = {'lgd_code', 'name', 'district', 'taluk'}
        if not reader.fieldnames or not required_columns.issubset(reader.fieldnames):
            raise ValueError(f"Unexpected Karnataka Panchayat CSV columns in {csv_path}")
        records = list(reader)

    if not records:
        raise ValueError(f"No Karnataka Panchayat records found in {csv_path}")

    cursor = conn.cursor()
    cursor.executemany("""
        INSERT INTO panchayats (name, code, block, district, state)
        VALUES (?, ?, ?, ?, 'Karnataka')
        ON CONFLICT(code) DO NOTHING
    """, [
        (
            record['name'].strip(),
            record['lgd_code'].strip(),
            record['taluk'].strip(),
            record['district'].strip()
        )
        for record in records
    ])

    cursor.execute("""
        INSERT INTO states (id, name, code, active)
        VALUES ('karnataka', 'Karnataka', 'KA', 1)
        ON CONFLICT(id) DO UPDATE SET name = excluded.name, active = 1
    """)

    districts = sorted({record['district'].strip() for record in records})
    cursor.executemany("""
        INSERT INTO districts (id, state_id, name, active)
        VALUES (?, 'karnataka', ?, 1)
        ON CONFLICT(id) DO UPDATE SET name = excluded.name, active = 1
    """, [(f"district:{district.lower().replace(' ', '-')}", district) for district in districts])

    taluks = sorted({
        (record['district'].strip(), record['taluk'].strip())
        for record in records
    })
    cursor.executemany("""
        INSERT INTO taluks (id, district_id, name, active)
        VALUES (?, ?, ?, 1)
        ON CONFLICT(id) DO UPDATE SET name = excluded.name, active = 1
    """, [
        (
            f"taluk:{district.lower().replace(' ', '-')}:{taluk.lower().replace(' ', '-')}",
            f"district:{district.lower().replace(' ', '-')}",
            taluk
        )
        for district, taluk in taluks
    ])

    cursor.executemany("""
        INSERT INTO gram_panchayats (id, taluk_id, name, lgd_code, active)
        VALUES (?, ?, ?, ?, 1)
        ON CONFLICT(id) DO UPDATE SET name = excluded.name, taluk_id = excluded.taluk_id, active = 1
    """, [
        (
            record['lgd_code'].strip(),
            f"taluk:{record['district'].strip().lower().replace(' ', '-')}:{record['taluk'].strip().lower().replace(' ', '-')}",
            record['name'].strip(),
            record['lgd_code'].strip()
        )
        for record in records
    ])

def seed_reference_data():
    """Import public reference data without creating demo users or records."""
    conn = get_db()
    try:
        import_karnataka_panchayats(conn)
        conn.commit()
    finally:
        conn.close()

if __name__ == '__main__':
    print("Initializing SmartGram database...")
    init_db()
    seed_reference_data()
    print("Database initialized and reference data imported successfully!")
