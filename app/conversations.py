"""Conversation memory: remembers each chat's messages so the model can see earlier turns.

Conversations are kept in the server's memory, so they are lost when the server restarts.

Each conversation belongs to whoever started it: a signed-in account (its user ID), or "anonymous" (None). The
memory is looked up by BOTH the owner and the conversation ID. So if someone else gets hold of a conversation ID,
it's just an empty, new conversation for them: they can't continue another person's chat, which may contain that
person's appointments.
"""

import uuid

# Only the most recent messages are sent to the model: 20 messages = 10 back-and-forth turns.
# This keeps requests small and fast, and stays within the model's context limit.
MAX_MESSAGES = 20

Owner = int | None  # a user ID, or None for someone who isn't signed in

# (owner, conversation ID) -> list of messages, e.g. {(7, "a1b2..."): [{"role": "user", "content": "Hi"}, ...]}
_conversations: dict[tuple[Owner, str], list[dict]] = {}


def new_conversation_id() -> str:
    """Create a random, hard-to-guess ID for a new conversation."""
    return uuid.uuid4().hex


def get_history(conversation_id: str, owner: Owner = None) -> list[dict]:
    """Return this owner's conversation so far (an empty list if they have none with this ID)."""
    return _conversations.get((owner, conversation_id), [])


def save_turn(conversation_id: str, user_message: dict, assistant_message: dict, owner: Owner = None) -> None:
    """Add one question and its answer, keeping only the most recent messages."""
    history = get_history(conversation_id, owner) + [user_message, assistant_message]
    _conversations[(owner, conversation_id)] = history[-MAX_MESSAGES:]
