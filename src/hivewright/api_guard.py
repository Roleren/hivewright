#!/usr/bin/env python3
"""api_guard.py - the ONE cost guard for Anthropic API-key runs (claude_api.sh, api_task.sh, tick.py API line).
Installed 2026-12-02 (Owner w68 decision 4: "25 a day without asking me"). Plan/INSTALL.md:
Never reads or prints the key.

  api_guard.py check <run_cap_usd>   -> "OK ..." (exit 0) or "FAIL <reason>" (exit 4)
  api_guard.py status                -> one line: today's spend, spent since as_of, % of credit (for tick.py)
Files (dir = env CLAUDE_API_DIR, default ~/.config/claude_api):
  ledger.tsv   utc<TAB>cost_usd<TAB>model<TAB>cwd<TAB>session<TAB>note   (shared by every API-key run)
  credit.json  {"balance_usd": 252, "as_of": "2026-12-02", "ledger_at_as_of": <ledger total at as_of>}
Guards: day   today's UTC ledger sum + run cap must stay <= API_DAY_CAP_USD (default 25)
        credit spent since as_of + run cap must stay < API_STOP_FRAC (default 0.80) x balance_usd
        no credit.json -> FAIL (balance unknown).
"""
import datetime, json, os, sys

DIR = os.environ.get("CLAUDE_API_DIR") or os.path.expanduser("~/.config/claude_api")
LEDGER, CREDIT = os.path.join(DIR, "ledger.tsv"), os.path.join(DIR, "credit.json")
DAY_CAP = float(os.environ.get("API_DAY_CAP_USD", "25"))
FRAC = float(os.environ.get("API_STOP_FRAC", "0.80"))


def figures():
    rows = []
    try:
        rows = [l.rstrip("\n").split("\t") for l in open(LEDGER) if l.strip()]
    except OSError:
        pass
    cost = lambda r: float(r[1]) if len(r) > 1 and r[1].replace(".", "", 1).isdigit() else 0.0
    total = sum(cost(r) for r in rows)
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    day = sum(cost(r) for r in rows if r[0].startswith(today))
    try:
        c = json.load(open(CREDIT))
        bal, base, asof = float(c["balance_usd"]), float(c.get("ledger_at_as_of", 0)), str(c.get("as_of", "?"))
    except Exception:
        bal = base = asof = None
    return total, day, bal, base, asof


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "status"
    total, day, bal, base, asof = figures()
    if mode == "status":
        if bal is None:
            print(f"API today ${day:.2f}/{DAY_CAP:.0f} | NO credit.json (ledger total ${total:.2f})"); return 0
        spent = total - base
        print(f"API today ${day:.2f}/{DAY_CAP:.0f} | since {asof} ${spent:.2f} of ${bal:.0f} credit ({spent / bal:.1%}; "
              f"stop at {FRAC:.0%})"); return 0
    if mode != "check" or len(sys.argv) < 3:
        print("usage: api_guard.py check <run_cap_usd> | status", file=sys.stderr); return 2
    cap = float(sys.argv[2])
    if bal is None:
        print("FAIL no credit.json (balance unknown): create it from the platform dashboard figure"); return 4
    spent = total - base
    if day + cap > DAY_CAP:
        print(f"FAIL day cap: today ${day:.2f} + run cap ${cap:.2f} > ${DAY_CAP:.2f}"); return 4
    if spent + cap >= FRAC * bal:
        print(f"FAIL credit stop: spent ${spent:.2f} since {asof} + run cap ${cap:.2f} >= {FRAC:.0%} of ${bal:.2f}"); return 4
    print(f"OK today ${day:.2f}/{DAY_CAP:.0f}, spent ${spent:.2f} of ${bal:.2f} since {asof} (stop at {FRAC:.0%})"); return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"FAIL guard error: {type(e).__name__}: {e}"); sys.exit(4)
