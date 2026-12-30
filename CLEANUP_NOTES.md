# SmartGram retired-module cleanup notes

## Removed from the application
- Retired camp public pages, registration/management routes, ASHA camp workflows, templates, and dedicated assets.
- Retired school complaint category and school-management page/route.
- Home page cards and citizen/officer/admin navigation links for both retired modules.
- Retired module entries from the active website-feedback choices.
- The unused community_modules.py implementation file.

## Preserved intentionally
- Existing SQLite database and uploaded complaint/budget evidence files.
- Historical SQL migration files. They remain on disk and are not deleted automatically.
- Existing health-related complaints, along with all other SmartGram workflows.
- Existing retired school complaints are retained as Village Problems / Other Village Problems records during schema cleanup; old feedback is retained as Overall Website feedback.
- English/Kannada support, login, email verification, password reset, complaint tracking, officer/admin workflows, budget verification, schemes, maps, notifications, and reports.

## Layout refinements
- Improved responsive grid sizing, card/header alignment, form width behavior, navigation wrapping, and small-screen dashboard KPI layout.

## Security and packaging
- The local `.env` file is intentionally excluded. Configure deployment secrets through environment variables; `.env.example` is included.
- Git internals and Python bytecode caches are excluded from this source archive.

## Validation
- Pylance/editor diagnostics report no errors in `database.py`, `app.py`, or `test_app.py`.
- Runtime compilation and Flask route/render tests were not executable here because the machine's Application Control policy blocked the selected Python interpreter. Run `python -m py_compile app.py database.py test_app.py` and the full test suite in the project environment before deployment.
