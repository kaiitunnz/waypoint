"""What a link may move, and how long a half-made one is kept."""

from datetime import timedelta

# One message's text, in characters.
MAX_MESSAGE_CHARS = 64_000
# Messages one link takes in, per hour.
MAX_MESSAGES_PER_HOUR = 60
# Answers two sessions on two servers may trade before one is refused.
MAX_CHAIN = 20
# A quiet spell after which the count of answers starts over.
CHAIN_QUIET = timedelta(minutes=30)
# A minted key nothing has taken up is gone after this long.
INVITE_TTL = timedelta(minutes=5)
# How long an outcome of a message is remembered, so a repeat is not delivered.
MESSAGE_MEMORY = timedelta(days=7)
# How often an unfinished linking or an unheard ending is tried again.
RETRY_SECONDS = 300.0
# A sender's title as the receiving server keeps it.
MAX_TITLE_CHARS = 200
