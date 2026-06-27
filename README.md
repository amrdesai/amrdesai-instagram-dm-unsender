# Instagram DM Bulk Unsender

A minimal **local** web tool to unsend your Instagram direct messages in a conversation, newest to oldest, with human-like random delays.

Project folder: `instagram-dm-unsender`

## Warning

- Uses Instagram's **unofficial/private API** via [instagrapi](https://github.com/subzeroid/instagrapi). This may violate Instagram's Terms of Service.
- Bulk unsending can trigger **rate limits, checkpoints, or temporary restrictions** on your account.
- Unsend removes messages from the chat for both people, but cannot undo notifications or previews already seen.
- **Use at your own risk.** Start with dry-run mode and conservative delays.

## Requirements

- Python 3.10+
- An Instagram account (2FA code required at login if enabled)

## Setup

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

pip install -r requirements.txt
```

## Run

```bash
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser.

## Boundary modes

### Stop at marker (default)
Unsend your messages from newest downward until a **stop text** is hit. That message and everything older is kept.

- Multiple stop texts supported (one per line)
- **Skip texts** never get unsent; the job keeps going into older messages

### Delete below anchor
Keep recent chat and the **anchor message**. Unsend only your messages **older** than the anchor.

### Stop before date (optional)
Halt when reaching messages older than the chosen date. Works with either mode.

## Usage

1. **Login** with your Instagram username and password. Session is saved to `session.json` locally.
2. Enter the **target username** (the person whose DM thread you want to clean up).
3. Choose a **boundary mode** and configure stop texts, skip texts, or anchor text.
4. Optionally set a **stop before date**.
5. Use **Preview** to count messages that would be unsent.
6. Enable **Dry run** to log actions without actually unsending.
7. Click **Start** to begin. Use **Stop** to cancel mid-run.

## Safety tips

- Preview and dry-run first.
- For large histories, use longer delays (20–45s) and run in batches (`max unsends per run`).
- If Instagram shows a challenge, stop and verify in the official app.
- Never commit or share `session.json`.

## Files

| File | Purpose |
|------|---------|
| `app.py` | Flask web server and API |
| `unsend_service.py` | Login, pagination, unsend logic |
| `human_delay.py` | Random delays and backoff |
| `session.json` | Persisted login (gitignored) |
