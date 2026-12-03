# agent_discord: talk to coordinator over Discord

**Setup guide (bot settings, personal server vs a private channel on a team server, TTS, security):** [DISCORD_SETUP.md](DISCORD_SETUP.md)


the owner's Discord messages (DM to the bot, or one configured channel) become `request` messages from `discord-owner` in
coordinator's agent_sync inbox, which wakes it (claude_wake_watch.py). coordinator answers with
`hivewright discord say "..."`; the bot posts the outbox to Owner. Only allowed Discord user IDs are
accepted; everything else is ignored and logged (`<state_dir>/discord/bot.log`).

Secrets: the bot token lives in `~/.config/agent_discord/token` (0600, container-local, never in shared folders or chat).

Setup (once):
1. https://discord.com/developers/applications -> New Application -> Bot -> Reset Token (copy it) and enable
   **Message Content Intent** (Privileged Gateway Intents).
2. OAuth2 -> URL Generator: scope `bot`, permissions Send Messages, Read Message History, Add Reactions, Attach Files;
   open the URL and add the bot to a private server of yours (a shared server is needed for DMs).
3. Put the token in a file on the server yourself (e.g. ~/discord_token.txt, written with an editor, never pasted into chat), then
   `hivewright discord setup --token-file ~/discord_token.txt --user-id <your Discord user id>`
   (Discord: Settings -> Advanced -> Developer Mode, then right-click your name -> Copy User ID); delete the token file after.
   Optional `--channel-id <id>` to use a channel instead of DMs.
4. coordinator starts the bot under the job runner (job `discord-bridge`).

Python: `pip install "hivewright[discord]"` (discord.py >= 2.3; on Python >= 3.13 also `audioop-lts`).

## Security model (review 2026-11-14, coordinator)

- Inbound identity = Discord's numeric author ID (`allowed_user_ids`, e.g. only the owner), set by Discord's
  servers; names, nicknames and avatars are ignored. Bot/webhook messages, other channels and threads are dropped.
- The weak link is local: the agent_sync inbox is plain files in the shared tree, writable by every agent and container
  that mounts it, so anyone there can send a message "from discord-owner". The bot therefore records every accepted
  message (inbox id, Discord message id, author id, sha256 of the body) in `~/.config/agent_discord/received.jsonl`
  (container-local, 0600), and `hivewright discord verify <inbox id>` checks a message against it.
  `claude_wake_watch.py` appends that verdict to every discord-* wake line. coordinator acts only on VERIFIED ones;
  NOT VERIFIED = possible forgery: do nothing, log it, tell Owner. `bot.log` is in the shared state dir: not evidence.
- Outbound goes to a private channel (private: @everyone denied). The server owner and the Admin role can still read it:
  no secrets, tokens or unpublished collaborator data in Discord messages.
- Bot application: owned by Owner, not public (only he can add it), in one server only.
- Not covered: a stolen Discord session of Owner (2FA protects logins, not a stolen session token) and processes running
  as the same Unix user in this container (they can read the token and ledger). High-impact actions requested over
  Discord (deletions, pushes, publishing, sheet writes > 100 rows) still get a confirmation in the reply first.
- Future users (e.g. a peer): give each an own sender name (discord-<name>) and treat their messages as questions only.
