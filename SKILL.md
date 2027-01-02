---
name: opengateway
description: >-
  Runs paid AI models through the user's OpenGateway key: speech from text (TTS, 음성 만들기),
  transcripts (STT, 받아쓰기), video (영상), answers from other LLMs (GPT, Claude, Gemini,
  DeepSeek), also several to compare (비교), yes/no, choice and score judgments (디시전), embeddings and text ranking (임베딩),
  pictures (이미지), and the OpenGateway balance and prices (잔액, 가격). Use for any of these jobs,
  or when the user names OpenGateway. Don't use for pictures or web searches that a built-in tool
  can do, unless the user names OpenGateway or one of its models.
license: MIT
compatibility: Python 3.9+ and network access. The user enters an OpenGateway API key once.
---

# OpenGateway

One script does everything. SKILL_DIR is the folder of this file; on Windows use `python`.

```bash
python3 "SKILL_DIR/scripts/opengateway.py" COMMAND --help
```

| The user wants | Command | Cost |
| --- | --- | --- |
| Another model's answer | `chat "PROMPT" [--model ID] [--file F] [--image F] [--web]` | per token |
| Several models' answers, to compare | `chat "PROMPT" --compare ID --compare ID` | per token, for each model |
| To go on with an earlier chat | `chat "PROMPT" --continue CONVERSATION` | per token, earlier turns included |
| Speech from text | `speak "TEXT"` or `speak --file F` | $10 per 1M characters |
| Text from a recording | `transcribe AUDIO [--language ko]` | $0.002 per minute |
| A new or changed picture | `image "PROMPT" [--from F]` | $0.010 each |
| A video of 4 to 15 seconds | `video "PROMPT" [--seconds 6]`, then `video-status JOB_ID` | $0.08 per second |
| Sorting, moderation, scoring | `decide "TEXT" --ask "QUESTION"`, see below | tiny |
| Vectors, or the best match | `embed TEXT... [--query Q]` | tiny |
| Balance, prices, one answer's cost | `balance`, `models [--for speak]`, `cost ID` | free |

`decide` answers with probabilities. Ask everything about one text in a single command:

```bash
decide "TEXT" --ask "Is it spam?" --choose "Which team? | billing | sales" --rate "How urgent? | low | high"
```

`chat` asks DeepSeek V4.1 Eco unless you pass `--model`. If the asked model is blocked or down,
another one answers: GPT-6 Luna, or else Claude Haiku 5.5. Both cost three to four times what Eco
does. When the details beside an answer hold `instead_of`, tell the user which model answered. Use
`--fallback ID` for another stand-in, and `--fallback none` when only that very model will do.
`--web` costs $0.007 a search with Eco and $0.010 with GPT-6 Luna.

`--compare` asks two to five models the same thing at once. Every one is billed, so say so before
you ask dear ones. A `partial_` total leaves out the `unpriced_models` and the web searches
of the `unpriced_searches`; say so. Tell the user where the answers differ instead of repeating them
all.

The details beside an answer hold a `conversation` value. When the user wants to go on with that
model, pass the value of the latest answer to `--continue`, with only the new question. It goes on
with the model that answered, also when that was a stand-in, so leave `--model` out. Don't repeat
what was said, and leave `--effort` and `--web` as they were, or the cheaper cache starts over;
`tokens_cached` shows what it saved. Chats are kept for 24 hours. If one is gone, start anew and put
what matters into the prompt.

Read `COMMAND --help` for the other options, not the source code. Everything you pass goes to
OpenGateway and the model's provider; the model sees nothing else of this conversation.

## Running it

- Run it **outside the terminal sandbox**, from the user's workspace. In a sandbox it reaches
  neither the network nor the key, and fails with "No OpenGateway API key" or "could not be reached".
- If the key is still missing outside the sandbox, give the user the `login` command from the error
  message to run in their own terminal. Never run `login` yourself, never ask for the key in the
  chat, and never open or print the key file.
- Allow paid commands up to 10 minutes. Put long or multi-line text in a file and use `--file`.
- Results are saved in the current folder, or in `--out` (a folder or file name). Answers and
  transcripts are printed unless you pass `--out`. Give the user the `saved_to` path.

## Money

- The user pays from their own balance. Before a video, and before more than about ten paid commands
  in a row, run the command with `--dry-run`, tell the user the price and wait for their yes.
- **Exit code 3** means the request may already have been billed. Tell the user; don't repeat it.
- The same request within an hour returns the earlier result for free. Add `--again` only when the
  user wants another version.
- Never order the same video twice. `video-status` without an ID lists earlier orders.

## Not possible

OpenGateway has no realtime voice model. `transcribe`, `chat` and `speak` in a row make a spoken
exchange in turns, but not a live one.
