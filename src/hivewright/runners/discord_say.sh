#!/bin/bash
# coordinator -> Owner on Discord: discord_say.sh "text" [--file path]   (queued in the outbox, posted by job discord-bridge)
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$B/plugins/discord" && exec "${HW_DISCORD_PYTHON:-python3}" -m agent_discord say "$@"
