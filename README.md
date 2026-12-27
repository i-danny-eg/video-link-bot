# video-link-bot

A Telegram bot: send it a video link, it sends the video back in the chat.

Built with `python-telegram-bot` and `yt-dlp`. It works with YouTube, TikTok,
Instagram, X/Twitter, Facebook, Vimeo, Reddit and the ~1800 other sites yt-dlp
knows, plus plain links to an `.mp4`/`.webm` file.

## The 50 MB limit

Telegram's Bot API lets a bot upload files up to about **50 MB**. Bigger files
need a self-hosted local Bot API server. This bot does not promise that: it
caps uploads at 49 MB, tries 720p first and steps down to 480p and 360p when a
file would be too big, and tells the person in chat when a video still does not
fit. It never tries an upload it knows Telegram will reject.

## What it does

| Situation | What happens |
| --- | --- |
| Link in a private chat | Downloads and sends the video back |
| Link in a group | Only when the bot is mentioned (`@yourbot link`) or the message replies to the bot |
| Site it cannot handle | "I don't support that site…" |
| Video over the limit | "That video is 80 MB, over Telegram's 50 MB limit…" |
| Private, deleted or blocked link | "I couldn't download that one…" |
| Site blocks the server (YouTube's bot check) | Says so plainly instead of failing silently |
| Someone floods it | One download at a time per person, plus a short cooldown |
| Arabic-speaking user | Replies in Egyptian Arabic; otherwise English |

Downloads land in a temporary directory that is deleted after every request.
Nothing is stored between messages.

## Environment variables

| Variable | Required | Meaning |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | yes | Token from @BotFather. The bot will not start without it. |
| `PORT` | no | Port to listen on in webhook mode. Render sets this. |
| `WEBHOOK_URL` | no | Public base URL. Render sets `RENDER_EXTERNAL_URL`, which is used automatically. With neither set, the bot long-polls (fine locally). |
| `WEBHOOK_SECRET` | no | Fixed webhook secret so restarts do not rotate it. |
| `MAX_CONCURRENT` | no | Parallel downloads, default 2. |
| `COOLDOWN_SECONDS` | no | Per-person cooldown, default 8. |
| `COOKIES_FILE` / `YT_COOKIES_B64` | no | Optional `cookies.txt` (path, or base64 of the file). Needed only where a site refuses server IPs, which in practice means YouTube. |

## Run locally

```bash
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN=...
python3 bot.py            # long polling
python3 -m unittest -v    # offline tests, no network, no token
python3 live_check.py     # real downloads from real links
```

## Deploy

`Dockerfile` installs ffmpeg (needed to merge video and audio) and runs the bot.
On a host that sets `RENDER_EXTERNAL_URL` or `WEBHOOK_URL`, it starts an aiohttp
server, registers the webhook and answers on `/` so health checks pass.
`render.yaml` describes the same service for a Render Blueprint.
