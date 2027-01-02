**English** | [한국어](README.ko.md)

# OpenGateway Skill

An agent skill that, with a single [OpenGateway](https://opengateway.ai/) key, lets you ask other models, create speech and transcribe audio, and handle images, videos, decisions, embeddings, and balance checks. It was built for Antigravity, and it also works with other agents that read `SKILL.md`.

> OpenGateway referral: https://opengateway.ai/?ref=EY8ZB6QM — This is a referral link. My share is 0%, and the referrer takes 100%.

- It is just `SKILL.md` and Python scripts. There is no server to keep running and no extra packages to install.
- Python 3.9 or later is required.
- This is not an official OpenGateway product.

## Installing in Antigravity

The commands below are the same in Terminal on Mac and PowerShell on Windows. On Windows, replace `python3` with `python`.

1. Download it into your skills folder.

   ```bash
   git clone https://github.com/human30/opengateway-skill "$HOME/.gemini/config/skills/opengateway"
   ```

2. Enter your API key once. It will not be shown on screen while you type, and after verifying that the key is valid, it is saved to `~/.config/opengateway/key` on your computer.

   ```bash
   python3 "$HOME/.gemini/config/skills/opengateway/scripts/opengateway.py" login
   ```

3. In a new conversation, try saying "Tell me my OpenGateway balance." It is a free lookup. If you are asked whether it may run outside the sandbox, please allow it.

To update, run `git -C "$HOME/.gemini/config/skills/opengateway" pull`. To change your key, repeat step 2, and to delete it, delete the `~/.config/opengateway` folder.

**If you already installed opengateway-mcp,** turn it off first so the two do not get mixed up. Run `agy plugin uninstall opengateway`, or in Antigravity go to **Plugins > Installed** and press **⋮** next to OpenGateway to turn it off.

## What it can do

All costs come out of your OpenGateway balance. Prices are the values seen on OpenGateway's model pages on 2026-12-26 (on 2026-12-29 for `chat`), so they may change.

| What you want to do | Command | Cost |
| --- | --- | --- |
| Ask another model, or several at once (including files, images, and web search) | `chat` | Per token. The default model `deepseek/deepseek-v4.1-flash-eco` costs $0.03 input and $0.12 output per 1 million tokens (90% off; the list price is $0.30 and $1.20). Each web search costs $0.007 more with the default model and $0.010 with GPT-6 Luna |
| Turn text into speech | `speak` | $10 per 1 million characters |
| Turn a recording into text | `transcribe` | $0.002 per minute |
| Create and edit images | `image` | The default model costs $0.010 per image |
| Create videos (4–15 seconds) | `video`, `video-status` | Per second: 480p $0.038, 768p $0.08, 2K $0.13 |
| Decisions (yes/no probabilities, choosing, scoring) | `decide` | Per token, very cheap |
| Embeddings, ranking passages by relevance to a question | `embed` | Per token |
| Balance, models and prices, the actual cost of a single response | `balance`, `models`, `cost` | Free |

You can ask the agent in natural language, or use it directly in the terminal. Options are listed under `opengateway.py <command> --help`.

**If a model is blocked, another one answers.** When the model you asked with `chat` is down, busy, or not allowed for your key, the next one answers instead. The order is `openai/gpt-6-luna`, then `anthropic/claude-haiku-5-5`. Both cost $0.10 input and $0.50 output per 1 million tokens, three to four times the default model's current price, and the result says which model answered and what it costs.

- To choose others, add `--fallback MODEL_ID`. Repeat it to set the order.
- To switch it off, add `--fallback none`. You can also just tell the agent.
- It does not move on when your request itself was refused, for example by a content policy.
- For a web search only GPT-6 Luna stands in, because Claude Haiku's page names no search price.
- Only `chat` does this. The other commands always use one model.

**You can ask several models at once.** Say "ask GPT-6 Luna and Claude Haiku the same thing and compare", or add `--compare MODEL_ID` two to five times. The models answer at the same time, their answers under each other. Each of them is billed, and the result shows the total. If the cost of one is not known, the sum is marked as `partial_` and the result names that model under `unpriced_models`. With `--web`, the sum includes the searches whose price is known; the models whose searches it leaves out are named under `unpriced_searches`. With `--dry-run` those are all of them, because nobody knows beforehand how often a model will search. If one fails, you still get the others, and nobody stands in for it.

**You can carry on a chat.** Say "ask that model again", or pass the `conversation` value of an answer with `--continue`. The earlier questions and answers go out once more with the new one, because models remember nothing by themselves. So a long chat costs more input each time, but models charge less for what is still in their cache. OpenGateway documents five minutes for that; Eco still had it after 58 minutes when we measured on 2026-12-25. The result shows how many tokens came from the cache. Changing the model, the reasoning effort or web search starts the cache over.

**Live (real-time voice conversation) is not supported.** OpenGateway has no real-time model.

Antigravity already has image generation and web search, so this skill is set up to be used only when you say "with OpenGateway."

## How it protects your money and files

- **It does not pay twice.** Paid requests are not retried automatically. They are sent again, or to the next model, only when OpenGateway replies that it rejected the request before starting.
- **It remembers the same request for one hour.** If you call it again, it returns the earlier result instead of charging you again. If a request was cut off without a response, it warns that you may have been charged and stops. Add `--again` only when you really want to create a new one. Videos are remembered for one day.
- **You can see the price first.** Add `--dry-run` to see only the price without sending the request. For `chat` it also shows the prices of the models that may stand in, and for several models the total. Nobody can know beforehand what comes from the cache, so the price of carrying on a chat is the one without it. For videos, the agent is set up to state the price and ask first.
- **Video ordering and retrieval are separate.** The job ID is kept, so you can retrieve it later.
- **It does not send secret files.** Images and audio are checked by their contents, and `.env` and key files are rejected.
- **It does not overwrite existing files.** It also does not save into system folders or folders such as `.ssh`.
- **The key is sent only to OpenGateway.** It lives in a file only you can read, and Antigravity's terminal sandbox cannot see this folder. However, commands you allow to run outside the sandbox can read it, so setting a usage limit on the key is safer.

Responses to recent requests, such as chat answers, transcripts and decisions, also remain in `~/.config/opengateway/requests` for one day. Video orders remain for 30 days. Old ones are deleted the next time you run a paid command. The empty files in `~/.config/opengateway/locks` only keep two commands from paying for the same request at once.

So that you can carry on a chat, your questions, pictures and the answers are kept in `~/.config/opengateway/conversations`, readable only by you, for 24 hours after the last answer. Older ones are deleted the next time you use `chat`. Set the environment variable `OPENGATEWAY_KEEP_CHATS=off` to keep no questions, pictures or answers of `chat`, neither there nor in `requests`. Then only a fingerprint of the request and its time are recorded, so that it is not paid for twice: if you repeat it within the hour, the command says that it was already billed and stops, because there is no answer left to show. `--again` asks and pays once more. The setting does not delete what was kept before, and it does not apply to other commands or to files you save with `--out`.

## Avoiding repeated prompts

By default, Antigravity asks about every command outside the sandbox. We recommend leaving paid commands as they are and allowlisting only the free lookups. Replace `/Users/나` with your home folder.

```text
command(python3 /Users/나/.gemini/config/skills/opengateway/scripts/opengateway.py balance)
command(python3 /Users/나/.gemini/config/skills/opengateway/scripts/opengateway.py models)
command(python3 /Users/나/.gemini/config/skills/opengateway/scripts/opengateway.py video-status)
```

## Using it with other agents

Download it into that agent's skills folder under the name `opengateway`. The key is shared. Instead of the key file, you can also provide the `OPENGATEWAY_API_KEY` environment variable.

## Code

Commands are in `opengateway.py`, networking is in `og_http.py`, and the key, files, and request records are in `og_local.py`.

```bash
python3 -m unittest discover -s tests
```

The tests use only a fake server, so they cost nothing.

MIT License.
