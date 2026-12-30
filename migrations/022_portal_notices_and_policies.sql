CREATE TABLE IF NOT EXISTS portal_notices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    title_kn TEXT,
    description TEXT NOT NULL,
    description_kn TEXT,
    category TEXT NOT NULL DEFAULT 'Announcement'
        CHECK(category IN ('Announcement', 'Scheme', 'Development', 'General')),
    publish_date TEXT NOT NULL,
    expiry_date TEXT,
    attachment_filename TEXT,
    attachment_stored_filename TEXT,
    attachment_content_type TEXT,
    is_published INTEGER NOT NULL DEFAULT 1,
    created_by_admin_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (created_by_admin_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_portal_notices_published_dates
    ON portal_notices(is_published, publish_date, expiry_date);

CREATE TABLE IF NOT EXISTS portal_settings (
    setting_key TEXT PRIMARY KEY,
    value_en TEXT NOT NULL DEFAULT '',
    value_kn TEXT NOT NULL DEFAULT '',
    updated_by_admin_id INTEGER,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (updated_by_admin_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS portal_policies (
    slug TEXT PRIMARY KEY,
    title_en TEXT NOT NULL,
    title_kn TEXT NOT NULL,
    content_en TEXT NOT NULL,
    content_kn TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '1.0',
    updated_by_admin_id INTEGER,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (updated_by_admin_id) REFERENCES users(id) ON DELETE SET NULL
);
