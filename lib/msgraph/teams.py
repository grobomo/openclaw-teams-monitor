"""MS Graph Teams Semantic Functions.

Layer 2: Teams-specific operations.
- list_chats: list all user's chats
- get_chat_messages: paginated message listing
- get_chat_message: single message by ID
- send_chat_message: send with optional @mentions
- resolve_quote_chain: follow quoted message chains
"""

import html
import json
import re
from typing import Any, Optional

from .client import GraphClient

MAX_CHAIN_DEPTH = 5


def list_chats(
    client: GraphClient,
    top: int = 50,
    chat_type: Optional[str] = None,
) -> list:
    """List chats for the authenticated user.

    Args:
        client: GraphClient instance
        top: Max results per page
        chat_type: Filter by type ('oneOnOne', 'group', 'meeting')
    """
    params: dict[str, str] = {'$top': str(top)}
    if chat_type:
        params['$filter'] = f"chatType eq '{chat_type}'"
    result = client.get('/me/chats', params=params)
    return result.get('value', [])


def get_chat_messages(
    client: GraphClient,
    chat_id: str,
    top: int = 50,
    order_by: Optional[str] = None,
) -> list:
    """Get messages from a Teams chat. Returns list of message dicts."""
    params = {'$top': str(top)}
    if order_by:
        params['$orderby'] = order_by
    result = client.get(f'/me/chats/{chat_id}/messages', params=params)
    return result.get('value', [])


def get_chat_message(
    client: GraphClient,
    chat_id: str,
    message_id: str,
) -> dict:
    """Get a single message from a Teams chat by ID."""
    return client.get(f'/me/chats/{chat_id}/messages/{message_id}')


def send_chat_message(
    client: GraphClient,
    chat_id: str,
    body: str,
    mentions: Optional[list] = None,
    content_type: str = 'html',
) -> dict:
    """Send a message to a Teams chat.

    Args:
        client: GraphClient instance
        chat_id: Teams chat ID
        body: Message body (HTML or text)
        mentions: Optional list of @mention dicts matching Graph API format
        content_type: 'html' (default) or 'text'

    Returns:
        The created message dict from Graph API
    """
    payload: dict[str, Any] = {
        'body': {
            'contentType': content_type,
            'content': body,
        }
    }
    if mentions:
        payload['mentions'] = mentions
    return client.post(f'/me/chats/{chat_id}/messages', body=payload)


# ── Reactions ────────────────────────────────────────────────────────

# Teams Graph API expects actual unicode emoji for reactions
REACTION_MAP = {
    'like': '👍',
    'heart': '❤️',
    'laugh': '😂',
    'surprised': '😮',
    'sad': '😢',
    'angry': '😡',
}


def _resolve_reaction(reaction_type: str) -> str:
    """Resolve a reaction name to its unicode emoji.

    Accepts both names ('like') and raw emoji ('👍').
    """
    if reaction_type in REACTION_MAP:
        return REACTION_MAP[reaction_type]
    # If it's already an emoji or other unicode, pass through
    if len(reaction_type) <= 4 and not reaction_type.isascii():
        return reaction_type
    raise ValueError(
        f"Invalid reaction '{reaction_type}'. "
        f"Use one of: {list(REACTION_MAP.keys())} or a unicode emoji."
    )


def set_reaction(
    client: GraphClient,
    chat_id: str,
    message_id: str,
    reaction_type: str,
) -> None:
    """Set a reaction on a Teams chat message.

    Args:
        client: GraphClient instance
        chat_id: Teams chat ID
        message_id: Message ID to react to
        reaction_type: Name (like/heart/laugh/surprised/sad/angry) or unicode emoji
    """
    emoji = _resolve_reaction(reaction_type)
    client.post(
        f'/chats/{chat_id}/messages/{message_id}/setReaction',
        body={'reactionType': emoji},
    )


def unset_reaction(
    client: GraphClient,
    chat_id: str,
    message_id: str,
    reaction_type: str,
) -> None:
    """Remove a reaction from a Teams chat message.

    Args:
        client: GraphClient instance
        chat_id: Teams chat ID
        message_id: Message ID to unreact
        reaction_type: Name (like/heart/laugh/surprised/sad/angry) or unicode emoji
    """
    emoji = _resolve_reaction(reaction_type)
    client.post(
        f'/chats/{chat_id}/messages/{message_id}/unsetReaction',
        body={'reactionType': emoji},
    )


# ── Quote Chain Resolution ───────────────────────────────────────────
# Ported from scripts/quote_chain.py for use with GraphClient

def _extract_quotes(attachments: list) -> list:
    """Extract quoted message info from attachment list."""
    quotes = []
    for att in (attachments or []):
        if att.get('contentType') != 'messageReference':
            continue
        try:
            ref = json.loads(att.get('content', '{}'))
        except (json.JSONDecodeError, TypeError):
            continue
        sender_info = ref.get('messageSender', {}).get('user', {})
        quotes.append({
            'message_id': ref.get('messageId', ''),
            'preview': ref.get('messagePreview', ''),
            'sender_name': sender_info.get('displayName', ''),
            'sender_id': sender_info.get('id', ''),
        })
    return quotes


def parse_message(msg: dict) -> dict:
    """Parse a raw Graph API message into a normalized dict.

    Returns dict with: message_id, sender_name, sender_id, text, timestamp,
    image_urls (list of hostedContent URLs for inline images),
    reactions (list of {type, user_name, user_id} dicts).
    """
    msg_id = msg.get('id', '')
    sender = msg.get('from', {}) or {}
    user = sender.get('user', {}) or {}
    sender_name = user.get('displayName', '')
    sender_id = user.get('id', '')
    body_html = msg.get('body', {}).get('content', '')
    text = _strip_attachment_tags(body_html)

    # Extract inline image URLs from <img> tags pointing to hostedContents
    image_urls = _extract_image_urls(body_html)

    # Extract reactions from the chatMessage reactions collection
    reactions = _extract_reactions(msg.get('reactions', []))

    return {
        'message_id': msg_id,
        'sender_name': sender_name,
        'sender_id': sender_id,
        'text': text,
        'timestamp': msg.get('createdDateTime', ''),
        'image_urls': image_urls,
        'reactions': reactions,
    }


def _extract_reactions(reactions_list: list) -> list:
    """Extract reactions from Teams chatMessage reactions collection.

    Each reaction has reactionType (like, heart, laugh, surprised, sad, angry)
    and user info.
    """
    result = []
    for r in reactions_list:
        result.append({
            'type': r.get('reactionType', ''),
            'user': r.get('user', {}).get('user', {}).get('displayName', ''),
            'user_id': r.get('user', {}).get('user', {}).get('id', ''),
        })
    return result


def _extract_image_urls(body_html: str) -> list:
    """Extract image URLs from Teams message HTML body.

    Teams inline images use <img src="https://graph.microsoft.com/v1.0/chats/.../messages/.../hostedContents/...">
    """
    urls = []
    for match in re.finditer(r'<img[^>]+src="([^"]+)"', body_html, re.IGNORECASE):
        url = match.group(1)
        if 'hostedContents' in url or 'graph.microsoft.com' in url:
            urls.append(url)
    return urls


def _strip_attachment_tags(html_body: str) -> str:
    """Remove <attachment> tags and HTML to get plain text.

    Handles Teams-specific quirks: <br>, block-level tags → newlines,
    double-encoded entities (&amp;lt; → <), and all HTML5 named entities.
    """
    text = re.sub(r'<attachment[^>]*></attachment>', '', html_body)
    # Convert line-break and block-level tags to newlines before stripping
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</?(div|p|tr|li|blockquote)[^>]*>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    # Decode entities — two passes for double-encoded (Teams sometimes sends &amp;lt;)
    text = html.unescape(text)
    text = html.unescape(text)
    # Collapse multiple blank lines but preserve single newlines
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def resolve_quote_chain(
    client: GraphClient,
    chat_id: str,
    message: dict,
    depth: int = 0,
) -> list:
    """Follow the quote chain for a message, fetching full text at each level.

    Returns list of dicts (oldest first):
        [{text, sender, sender_id, timestamp, message_id}, ...]
    """
    chain = []
    quotes = _extract_quotes(message.get('attachments', []))

    if quotes and depth < MAX_CHAIN_DEPTH:
        for quote in quotes:
            msg_id = quote.get('message_id', '')
            if not msg_id:
                chain.append({
                    'text': quote.get('preview', ''),
                    'sender': quote.get('sender_name', ''),
                    'sender_id': quote.get('sender_id', ''),
                    'timestamp': '',
                    'message_id': '',
                })
                continue
            try:
                quoted_msg = client.get(f'/me/chats/{chat_id}/messages/{msg_id}')
                sub_chain = resolve_quote_chain(client, chat_id, quoted_msg, depth + 1)
                chain.extend(sub_chain)
            except Exception:
                chain.append({
                    'text': quote.get('preview', ''),
                    'sender': quote.get('sender_name', ''),
                    'sender_id': quote.get('sender_id', ''),
                    'timestamp': '',
                    'message_id': msg_id,
                })

    # Add current message
    body_html = message.get('body', {}).get('content', '')
    own_text = _strip_attachment_tags(body_html)
    sender = message.get('from', {})
    sender_name = ''
    sender_id = ''
    if sender and sender.get('user'):
        sender_name = sender['user'].get('displayName', '')
        sender_id = sender['user'].get('id', '')

    chain.append({
        'text': own_text,
        'sender': sender_name,
        'sender_id': sender_id,
        'timestamp': message.get('createdDateTime', ''),
        'message_id': message.get('id', ''),
    })

    return chain


def build_full_text(chain: list) -> str:
    """Build complete text from a quote chain for classification.
    Quoted messages prefixed with '>' like email quoting."""
    if not chain:
        return ''
    parts = []
    for msg in chain[:-1]:
        sender = msg.get('sender', '')
        text = msg.get('text', '')
        prefix = f'> {sender}: ' if sender else '> '
        parts.append(f'{prefix}{text}')
    parts.append(chain[-1].get('text', ''))
    return '\n'.join(parts)
