# openclaw-teams-monitor

OpenClaw-native Microsoft Teams integration via MS Graph API. Monitors Teams chats, queues messages for your OpenClaw agent to respond to, and posts replies back.

## What It Does

- **Polls configured Teams chats** via Graph API (not all 2000+ chats — only ones you configure)
- **Activity-gated polling** — only polls chats with send/receive activity in the last 24 hours
- **Chat access policy** — DMs disabled by default, group chats read-only by default, write access always explicit
- **Message queue** — inbound messages queued for OpenClaw agent processing, outbound replies queued for posting
- **Central tracker** — tracks response gaps, pending replies, and metrics across all chats
- **Verified sends** — reads back messages after posting to confirm delivery

## Architecture

```
Teams Chats (Graph API)
        |
    [teams_service.py]  ← systemd service, polls every 3-5s
        |
    activity gate ← only poll chats active in last 24h
        |
    [inbound_queue.json] → OpenClaw agent processes
        |
    [queue_reply.py] ← agent queues reply
        |
    [outbound_queue.json] → service posts to Teams
        |
    [tracker.py] ← tracks gaps + metrics
```

## Components

| Component | Purpose |
|-----------|---------|
| `teams_poller/teams_service.py` | Main systemd service — polls chats, posts replies |
| `teams_poller/poll_teams.py` | Single-poll logic, state management, message parsing |
| `teams_poller/queue_reply.py` | CLI to queue outbound replies (stdin-based, safe) |
| `teams_poller/send_card.py` | Send adaptive cards to Teams |
| `teams_poller/send_reaction.py` | Send emoji reactions to messages |
| `teams_poller/send_reply.py` | Direct Graph API reply posting |
| `teams_tracker/tracker.py` | Central response tracker (SQLite) |
| `teams_tracker/check_gaps.py` | Find unanswered messages across chats |
| `lib/msgraph/` | MS Graph API client library (auth, client, Teams helpers) |

## Setup

### 1. Authentication

Uses MS Graph delegated auth with a refresh token. You need:
- An Entra ID app registration with `Chat.Read`, `Chat.ReadWrite`, `ChatMessage.Send` permissions
- A refresh token (obtained via device code flow or similar)

Store credentials in your OS keyring:
```bash
python3 -c "import keyring; keyring.set_password('msgraph', 'refresh_token', 'your-token')"
python3 -c "import keyring; keyring.set_password('msgraph', 'client_id', 'your-client-id')"
python3 -c "import keyring; keyring.set_password('msgraph', 'tenant_id', 'your-tenant-id')"
```

### 2. Configuration

Copy `config.example.json` to your OpenClaw workspace as `scripts/teams-poller/config.json` and add your chat IDs.

### 3. Systemd Service

```ini
[Unit]
Description=Teams Chat Poller Service
After=network.target

[Service]
ExecStart=/usr/bin/python3 /path/to/teams_poller/teams_service.py --interval 3
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable teams-poller
systemctl --user start teams-poller
```

### 4. OpenClaw Integration

The service wakes OpenClaw when new messages arrive. Configure your agent's heartbeat to check for response gaps:

```bash
python3 teams_tracker/check_gaps.py --minutes 10 --enriched
```

## Chat Access Policy

See [CHAT-ACCESS-POLICY.md](CHAT-ACCESS-POLICY.md) for the full policy. Summary:

| Chat Type | Default | Override |
|-----------|---------|----------|
| DM (1:1) | `disabled` | Opt-in only |
| Group chat | `read-only` | Opt-out via `disabled` |
| Write access | Never auto | Always opt-in |
| Bot-created | `read-write` | Auto-granted |

## Sending Replies

Always via stdin — never positional args:
```bash
echo "Your reply here" | python3 teams_poller/queue_reply.py --chat-id "19:abc123@thread.v2"
echo "Your reply" | python3 teams_poller/queue_reply.py --chat "My Group Chat"
```

## License

MIT
