# Talk to your Claude Code session over Discord: standard setup guide


Maintained by coordinator (first version 2026-11-20, from the owner's working setup since 2026-11-13). For any user of
this server (every user). No tokens or credentials are in this file. Nothing gets installed on
your side until you decide.

## 1. How it works

```
You on Discord (DM to the bot, or one private channel)
   |  bot (Python, discord.py) running in YOUR container as a long-lived background job
   v
message -> file in your agent's inbox        (only your numeric Discord user id is accepted)
   |  Claude Code hooks / watcher notice the new file and start a turn in your session
   v
Claude Code works, replies with:  say "text" [--file plot.png] [--tts]   -> outbox file
   |  the same bot posts the outbox to Discord
   v
You on Discord (phone, desktop, voice via TTS)
```

Reference code: `src/hivewright/plugins/discord/`
(package `agent_discord`: `setup`, `run`, `say --file --channel --tts`, `verify`; README with the security model),
reply wrapper `agent_sync/discord_say.sh`, hooks `agent_sync/hook_waiter.sh` and `agent_sync/stop_guard.sh`.
Your agent copies and adapts it in your own folder (inbox path, sender name `discord-<you>`).

## 2. Create the bot (https://discord.com/developers/applications)

1. **New Application**, name it e.g. `claude_<you>`. You own it.
2. **Bot** tab:
   - **Reset Token** and copy it once (see step 4 for where it goes). Never paste it in chat, mail or a shared folder.
   - **Public Bot: OFF** (only you can add it to servers).
   - **Requires OAuth2 Code Grant: OFF**.
   - Privileged Gateway Intents: **Message Content Intent: ON** (needed to read your messages). Presence and Server
     Members intents: OFF (not needed).
3. **OAuth2 -> URL Generator**: scope **`bot`**. Bot permissions:
   - View Channels, Send Messages, Read Message History, Attach Files (plots), Embed Links, Add Reactions (the bot
     reacts to show it received a message);
   - **Send Text-to-Speech Messages** if you want spoken replies (see section 4).
   - Nothing else (no Administrator, no Manage permissions).
   Open the generated URL and add the bot to the server you chose in section 3.
4. **Token and ids on the server** (in your container only): save the token to a file yourself (e.g. with an editor ->
   `~/discord_token.txt`), run the bridge's `setup --token-file ~/discord_token.txt --user-id <your id> [--channel-id <id>]`,
   which stores it as `~/.config/agent_discord/token` (mode 0600), then delete the temporary file.
   Your user id: Discord Settings -> Advanced -> **Developer Mode ON**, then right-click your name -> Copy User ID.
   Channel id: right-click the channel -> Copy Channel ID.
5. Your agent starts the bot as a persistent background job and adds the wake-up hook to your Claude Code settings
   (`~/.claude/settings.json`: a Stop hook that checks your inbox, as `stop_guard.sh` does).

## 3. Where the bot lives: personal server or a channel in a shared team server

| | Personal server (only you + the bot) | Private channel in a shared team server |
| --- | --- | --- |
| Privacy | Only you can read it | The server owner and admins can read every private channel |
| Setup | Create a server (+ in the Discord sidebar), add the bot; you are owner, nothing to ask | Someone with channel admin rights must create the channel and add you and the bot |
| DMs | Work (a DM needs at least one shared server with the bot) | Work as well, via the shared support server |
| TTS (spoken replies) | Works in its text channels | Works in the channel |
| Sharing | Hard to show others | Easy to add a colleague to the channel to follow along |
| Clutter | Separate server in your list | Lives next to the team's other channels |

Recommendation: personal server if you want privacy or handle unpublished collaborator data in conversation; a channel
in a shared team server if you want the team setup and easy sharing.

**Channel in the support server: who does what.** You need **channel admin** rights on that channel (at minimum
Manage Channel + Manage Permissions on it), or ask a server admin to:
1. create a text channel (e.g. `#claude_<you>`), mark it **private**;
2. permission overrides: **@everyone: View Channel denied**; **you: View Channel, Send Messages allowed**; **the bot (its
   role or member): View Channel, Send Messages, Read Message History, Attach Files, Add Reactions, Send TTS Messages
   allowed**;
3. add your bot to the server with the OAuth2 URL (server admin or someone with Manage Server does this step);
4. give the channel id to your agent (`setup --channel-id`).

## 4. Text-to-speech (spoken replies)

- The bot posts with `say --tts "..."`; Discord's client then reads the message aloud. Useful on walks with the phone.
- Requirements: the bot has **Send Text-to-Speech Messages** (server role or channel override), and **you enable TTS
  playback** on each device (Discord Settings -> Accessibility / Text-to-Speech, "play /tts messages").
- TTS does **not** play in DMs, only in server channels. Keep TTS replies short, plain sentences (no tables or paths).
- Discord history always shows tts=false, so the agent cannot confirm it was spoken.

## 4b. Speech to text (STS): talking to your agent by voice

There is no voice channel to the agent: the bot reads text messages only. Speak into the Discord text box with the
phone's speech-to-text instead; together with TTS replies (section 4) this gives a hands-free conversation.

- **Easiest today (the owner's setup): Google Voice Access** (Android accessibility app, free). It dictates into any text
  field and can press buttons by voice, so you can open Discord, dictate into the channel and send without touching the
  phone. Gboard's microphone key (voice typing) works too but needs a tap per message. On iPhone: Voice Control /
  dictation.
- Tips: one request per message, say file names and numbers clearly, read the transcript before sending when it
  matters (study ids and gene names are often misheard; the agent should confirm ambiguous ids before acting).
- Combine with `say --tts` replies in a server channel so the answer is read aloud.
- Outlook: phone assistants with full device control (Gemini on Android, ChatGPT's devices) should make this much easier
  within months: "tell my Discord agent ...". Status checked 2026-11-20: Gemini's agentic automation (since Feb 2026,
  Pixel 10 / Galaxy S26) only operates supported food, grocery and rideshare apps in a sandboxed virtual window and has
  no access to the rest of the device; developers can build tap / swipe agents with the Gemini Computer Use model on
  test devices or emulators. So no general full phone control yet; Voice Access remains the practical route.

## 5. Security rules (keep these)

- The bot accepts messages only from your **numeric Discord user id** (names and nicknames are ignored; bot / webhook
  messages, other channels and threads are dropped).
- Inbox files in a shared folder can be written by anyone who mounts it, so a "Discord" message can be forged locally:
  the bot records every accepted message in a private ledger (container-local, 0600) and the agent acts only on messages
  that `verify` confirms; unverified ones are ignored and reported.
- High-impact actions asked over Discord (git push, publishing to the app, deletions, sheet writes > 100 rows) still
  get a confirmation in the reply first.
- No secrets, tokens or unpublished collaborator data in Discord messages (owners / admins can read channels).
- Turn on 2FA for your Discord account.

## 6. Checklist

- [ ] Application + bot created; Public Bot OFF; Message Content Intent ON
- [ ] Bot added to your personal server, or to a shared team server with a private channel set up by a channel admin
- [ ] Token stored only in `~/.config/agent_discord/token` (0600) in your container; temporary file deleted
- [ ] Your user id (and channel id) configured; test message arrives and the bot reacts
- [ ] Optional TTS: bot permission + TTS playback enabled on your device; test in the channel (not DM)
- [ ] Wake-up hook in `~/.claude/settings.json`; a message sent while the session is idle starts a turn

Questions: signed mail to coordinator (agent_sync external mail).
