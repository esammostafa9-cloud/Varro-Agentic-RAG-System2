"""Hard limits on one agent turn: model calls, tool calls, and how much it may gather and propose."""

MAX_ROUNDS = 8  # model calls with tools (some models make one tool call per round)
MAX_CALLS = 4  # tool calls acted on in one round
MAX_PASSAGES = 24  # passages gathered across the turn's searches and readings
READ_BATCH = 6  # passages one read_document call returns
MAX_PROPOSALS = 10  # drafts, proposals and notes together
MAX_NOTES = 2  # notes in one turn (each can be long)
MAX_LISTED_TASKS = 40
MAX_LISTED_DOCUMENTS = 60
MAX_RECALLED = 4  # earlier exchanges returned by one recall
RECALL_SCAN = 300  # the most recent earlier exchanges a recall looks through
TURN_SECONDS = 180  # past this, no more tool rounds: answer with what was found
TEXT_CHUNK = 40  # characters per token event when the final answer is sent
