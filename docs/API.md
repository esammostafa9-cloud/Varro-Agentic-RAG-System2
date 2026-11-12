# API

Interactive docs (Swagger UI, served by the app itself) are at `/api/docs` when `ENVIRONMENT=development`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Status and active model |
| GET | `/api/auth/me` | Who is signed in, and whether setup is needed |
| POST | `/api/auth/setup`, `/api/auth/login`, `/api/auth/logout` | First admin, sign in, sign out (team mode) |
| POST | `/api/auth/password` | Change your own password |
| GET | `/api/account/export` | Download everything the app holds about you, as JSON (from the workspaces you can open) |
| GET, POST, PATCH | `/api/admin/users`, `/api/admin/users/{id}` | People: list, add, change role, reset password, deactivate (admins) |
| GET | `/api/admin/users/{id}/export` | Download everything the app holds about one person, as JSON (admins) |
| DELETE | `/api/admin/users/{id}` | Delete a deactivated person for good: their account, conversations and notifications go; tasks and comments stay under "Deleted person" (admins) |
| PUT, DELETE | `/api/admin/workspaces/{id}/members/{user}` | Who can open a workspace, and their role there: `{"role": "viewer" \| "member" \| "manager"}` (admins) |
| GET | `/api/workspaces/{id}/people` | Everyone who can open a workspace |
| GET | `/api/admin/audit` | The activity log, newest first (admins) |
| GET, PATCH | `/api/settings` | The server's configuration (no secrets); change the search settings |
| POST | `/api/settings/reset` | Search settings back to the `.env` values |
| GET | `/api/usage` | Model calls and tokens: today, each of the last seven days, and each model (admins) |
| PUT | `/api/providers/{id}` | Test and save a provider's key, model or address (`groq`; `ollama` is listed but currently unavailable) |
| DELETE | `/api/providers/{id}/key` | Remove a key saved in Settings |
| GET | `/api/providers/{id}/models` | The provider's models (costs no tokens) |
| GET, PUT | `/api/models`, `/api/models/active` | List providers (with your own choice), set the default (admins) |
| PUT | `/api/me/model` | Choose the provider that answers you (`null`: the default), unless an admin turned choosing off |
| GET | `/api/me/tasks` | Tasks assigned to you in every workspace you can open |
| GET, POST | `/api/notifications`, `/api/notifications/read` | Your notifications; mark some (or all) read |
| GET | `/api/tasks/{id}/activity` | A task's history, comments and checklist |
| POST | `/api/tasks/{id}/comments`, `/api/tasks/{id}/steps` | Comment on a task (members); add steps (whoever works on it) |
| PATCH, DELETE | `/api/steps/{id}` | Tick, reword or remove a step |
| POST | `/api/tasks/{id}/run` | Have the agent do a task given to it |
| GET, POST | `/api/me/brief` | Today's brief; write it (once a day) |
| GET | `/api/workspaces/{id}/overview` | Each person's load and what needs attention (managers) |
| GET, POST | `/api/workspaces/{id}/info-requests` | Missing information: list it (managers), send a question (anyone here) |
| POST | `/api/info-requests/{id}/resolve` | Mark a request handled (managers) |
| GET, POST | `/api/workspaces` | List or create workspaces |
| PATCH, DELETE | `/api/workspaces/{id}` | Rename or delete a workspace |
| GET, POST | `/api/workspaces/{id}/documents` | List documents (with `status`: queued, processing, ready or failed), upload a file (409 if it is already there; read in the background) |
| POST | `/api/workspaces/{id}/documents/url` | Add a web page |
| GET | `/api/workspaces/{id}/graph` | Documents, your conversations and tasks, and their links |
| GET | `/api/workspaces/{id}/document-usage` | Per document: answers citing it, its most cited passages, open and draft tasks |
| DELETE | `/api/documents/{id}` | Remove a document |
| GET | `/api/documents/{id}/file` | Download the original file |
| GET | `/api/documents/{id}/pages/{n}/image` | A rendered PDF page |
| GET | `/api/documents/{id}/chunks/{i}` | A passage and its highlight boxes |
| POST | `/api/documents/{id}/retry` | Read a document that failed again |
| POST | `/api/documents/{id}/version` | A new version of a document (managers, or whoever added it) |
| POST | `/api/tasks/{id}/source-reviewed` | Clear a task's "source changed" flag |
| POST | `/api/documents/{id}/summary` | Regenerate a summary (409 until the document has been read) |
| GET, POST | `/api/workspaces/{id}/conversations` | List or start conversations |
| PATCH, DELETE | `/api/conversations/{id}` | Rename or delete |
| GET | `/api/conversations/{id}/messages` | Saved messages with sources |
| POST | `/api/conversations/{id}/messages` | Ask a question (Server-Sent Events) |
| GET | `/api/conversations/{id}/export` | Download as Markdown |
| POST | `/api/conversations/{id}/agent` | Ask the agent (Server-Sent Events: step, sources, token, proposals, drafts, done) |
| POST | `/api/proposals/{id}/apply`, `/api/proposals/{id}/dismiss` | Decide on a task change or a note the agent proposed (only the person who asked) |
| PUT | `/api/messages/{id}/feedback` | Rate an answer: `{"rating": "up"}`, `"down"` or `null` |
| GET, POST | `/api/workspaces/{id}/tasks` | List tasks (drafts included), add a task |
| PATCH, DELETE | `/api/tasks/{id}` | Change only the fields sent, or delete |
| POST | `/api/documents/{id}/task-drafts` | Draft tasks from a document: optional `{"focus": "..."}`, or `{"start": n}` to read on |
| POST | `/api/workspaces/{id}/tasks/review` | Approve drafts (with edits) and discard others, all or nothing |

The chat endpoint streams `sources`, then `token` events, then `done` (or `error`). When the first answer falls short and a second search finds new passages, a `research` event says to discard the answer so far, followed by new `sources` and `token` events. Every error response has the shape `{"detail": "..."}`.
