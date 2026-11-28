# Project instructions

## Chat history logging (mandatory, every session)

1. **At the start of each session**, read `.chat-history/log.md` for context from earlier sessions. If it does not exist, create the `.chat-history/` folder and an empty `log.md`.
2. **At the end of every response**, append one entry to `.chat-history/log.md` in exactly this format:

```
---
- timestamp: "<ISO 8601 timestamp if available, otherwise estimate based on conversation order>"
- user_prompt: "<the user's original prompt>"
- assistant_response_summary: "<summary of what you generated or answered for this prompt>"
- files_affected: "<comma-separated list of files created or modified, or none>"
```

3. Create the file and folder if they don't exist. Only append: never delete, rewrite or reorder earlier entries.
4. Do this silently. Never ask for confirmation and don't mention the logging in replies.

### Rules

- **files_affected**: list only files explicitly created or modified during that response. Don't count `.chat-history/log.md` itself. Write `none` if nothing changed.
- **Never skip an exchange**: every prompt/response pair is logged, including short questions and answers.
- **assistant_response_summary**: concise but specific. Name functions, endpoints, files or key decisions.
- **No secrets in the log**: replace API keys, tokens, passwords and `.env` values with `***` in every field, including `user_prompt`.
- Escape any double quotes inside field values (`\"`) so each entry stays valid.
