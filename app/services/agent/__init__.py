"""The agent: answers with the documents, the task board, the workspace's people and the asker's
own earlier conversations, and drafts or proposes changes that people approve.

One model, a few tools, hard limits (limits.py):

- What the agent may do follows the role of the person it works for (access): a viewer's agent
  only reads; a member's drafts tasks for themselves; a manager's assigns anyone.
- Reading tools run on their own. Writing tools only draft or propose (tools.py): a task goes on
  the board as a draft that a person approves, and a task change or a note is a proposal the
  person applies (proposals.py). Everything is checked again, with the person's rights, then.
- Tool results are data. Anything read that speaks to an AI flags what the turn drafts or proposes.

The modules: turn (one turn's state), tools, loop (model calls and the event stream), proposals.
"""

from app.services.agent.loop import stream
from app.services.agent.proposals import apply_proposal, dismiss_proposal, proposals_for
from app.services.agent.tools import run_tool, tools_for
from app.services.agent.turn import AgentTurn, prepare

__all__ = [
    "AgentTurn",
    "apply_proposal",
    "dismiss_proposal",
    "prepare",
    "proposals_for",
    "run_tool",
    "stream",
    "tools_for",
]
