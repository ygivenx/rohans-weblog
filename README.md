# Rohan Singh's Weblog

A Django-based personal blog with support for blog posts, TIL entries, bookmarks, and LaTeX math rendering.

## Features

- Blog posts with markdown support
- Today I Learned (TIL) entries
- Bookmarks
- Full-text search
- LaTeX math rendering with MathJax
- Syntax highlighting for code blocks
- Tag system
- RSS feeds for posts (`/posts/rss/`), TILs (`/til/rss/`), digests (`/digests/rss/`) and daily briefings (`/briefings/rss/`)

## Local Development

### Prerequisites

- Python 3.10+
- [uv](https://github.com/astral-sh/uv) package manager

### Setup

1. Clone the repository:
   ```bash
   git clone <your-repo-url>
   cd rohans-weblog
   ```

2. Install dependencies:
   ```bash
   uv sync
   ```

3. Run migrations:
   ```bash
   uv run python manage.py migrate
   ```

4. Create a superuser:
   ```bash
   uv run python manage.py createsuperuser
   ```

5. Run the development server:
   ```bash
   uv run python manage.py runserver
   ```

6. Visit `http://127.0.0.1:8000/` in your browser.

## Deployment to Hostinger

This project is ready to deploy on a Hostinger VPS using Gunicorn + Nginx.

### Quick Steps

1. Provision a Hostinger VPS and point your domain DNS to the server.
2. Install system dependencies (`python3`, `python3-venv`, `nginx`, `git`).
3. Clone this repository on the server.
4. Set production environment variables.
5. Run migrations and collect static files.
6. Configure a `systemd` service for Gunicorn.
7. Configure Nginx reverse proxy and enable HTTPS.

For complete, copy-paste instructions, see [`HOSTINGER_SETUP.md`](HOSTINGER_SETUP.md).

## Project Structure

```
rohans-weblog/
├── blog/                    # Django app
│   ├── models.py           # BlogPost, TIL, Bookmark, Tag models
│   ├── views.py            # View functions
│   ├── urls.py             # URL routing
│   ├── admin.py            # Django admin configuration
│   ├── templates/          # HTML templates
│   ├── management/         # Custom management commands
│   └── utils.py            # Utility functions (markdown rendering)
├── rohans_weblog/         # Django project settings
│   ├── settings.py         # Django settings
│   ├── urls.py             # Root URL configuration
│   └── wsgi.py            # WSGI configuration
├── static/                # Static files (images, CSS)
├── build.sh               # Build script for production-style setup
├── Procfile               # Optional process file (legacy)
└── pyproject.toml         # Python dependencies
```

## Management Commands

### Digest research and editorial review

See the [research and publishing guide](research/README.md) for run history,
draft revisions, visual explainers and the manual Medical Weekly workflow.

### Email digests to subscribers

The first time a digest is published, one `DigestDelivery` row is queued for each
active subscriber who signed up for digests. The `send-digest-emails` Dagu job sends
the queue every 10 minutes through the SMTP server in `EMAIL_HOST`, `EMAIL_PORT`,
`EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD`, from `DIGEST_FROM_EMAIL`. Every email
carries an unsubscribe link. Editing or republishing an edition does not resend it.

Nothing is queued or sent until `DIGEST_EMAILS_ENABLED=true`. Before turning it on,
subscribe with your own address and send yourself the latest digest:

```bash
uv run python manage.py send_digest_emails --test-to you@example.com
```

### Import Posts

Posts live in the database. To import markdown files with YAML frontmatter,
point the command at the folder that holds them:

```bash
uv run python manage.py import_posts --posts-dir /path/to/posts
```

Options:
- `--update`: Update existing posts
- `--skip-existing`: Skip posts that already exist
- `--posts-dir`: Folder of markdown files to import (needed, because the default `content/posts` is no longer in the repository)

## Environment Variables

### Required for Production
- `DJANGO_SECRET_KEY`: Django secret key
- `DJANGO_ALLOWED_HOSTS`: Comma-separated list of allowed hosts
- `DATABASE_URL`: PostgreSQL connection string

### Optional
- `DJANGO_DEBUG`: Set to `False` in production (default: `True`)

## License

Personal project - All rights reserved.
