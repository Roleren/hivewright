## Coordination (hivewright)
- Start of every turn and before any install, restart or shared write: `hivewright sync inbox --agent <you>`.
- While waiting for a handoff: `hivewright sync wait --agent <you> --timeout 1800` (exit 0 = message, 2 = timeout).
- Find earlier work first: `hivewright hm "<words>"`. Long jobs: `hivewright sync job add ... -- <argv>`.
