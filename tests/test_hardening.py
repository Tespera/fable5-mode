#!/usr/bin/env python3
"""Tests for the hardening levers (machine evidence, replay, judgment tags,
light mode, structural fail-streak). Same conventions as test_guards.py."""
import json, os, subprocess, tempfile, shutil, sys, time

HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks")
SPAWN = os.path.join(HOOKS, "fable_spawn_guard.py")
CLOSE = os.path.join(HOOKS, "fable_close_guard.py")
EVLOG = os.path.join(HOOKS, "fable_evidence_log.py")
STREAK = os.path.join(HOOKS, "fable_fail_streak.py")
INJ = os.path.join(HOOKS, "fable_profile_inject.py")

passed = failed = 0
def check(name, got, want):
    global passed, failed
    ok = got == want
    print(("PASS" if ok else "FAIL"), name, "got=%s want=%s" % (got, want))
    if ok: passed += 1
    else: failed += 1

def run(script, payload, env=None):
    e = dict(os.environ); e.update(env or {})
    p = subprocess.run([sys.executable, script], input=json.dumps(payload),
                       capture_output=True, text=True, env=e)
    return p.returncode

def run_out(script, payload, env=None):
    e = dict(os.environ); e.update(env or {})
    p = subprocess.run([sys.executable, script], input=json.dumps(payload),
                       capture_output=True, text=True, env=e)
    return p.returncode, p.stdout, p.stderr

tmps = []
def proj(ledger=None, evlog=None):
    d = tempfile.mkdtemp(prefix="fbhard_")
    tmps.append(d)
    os.mkdir(os.path.join(d, ".git"))
    fd = os.path.join(d, ".fable"); os.mkdir(fd)
    if ledger is not None:
        with open(os.path.join(fd, "LEDGER.md"), "w") as f: f.write(ledger)
    if evlog is not None:
        with open(os.path.join(fd, "evidence.jsonl"), "w") as f:
            for rec in evlog:
                f.write(json.dumps(rec) + "\n")
    return d

BIG = "x" * 2000
SMALL = "y" * 100
OK = {"ts": 1.0, "exit": 0}

# ---- #1 machine-written evidence ----
# 1. logger appends a record with the real exit code
d = proj(ledger="- [ ] 1. card\n")
run(EVLOG, {"cwd": d, "tool_name": "Bash",
            "tool_input": {"command": "pytest -q"},
            "tool_response": {"stdout": "21 passed", "exitCode": 0}})
lp = os.path.join(d, ".fable", "evidence.jsonl")
rec = json.loads(open(lp).read().strip())
check("evlog/records-cmd", rec["cmd"], "pytest -q")
check("evlog/records-exit", rec["exit"], 0)

# 2. close guard: cited command with successful run in log -> allow
d = proj(ledger="- [x] 1. done -- evidence: `pytest -q` 21 passed\n",
         evlog=[dict(OK, cmd="cd /x && pytest -q", tail="21 passed")])
check("evlog/cited-and-ran-allows", run(CLOSE, {"cwd": d}), 0)

# 3. cited command NOT in log -> BLOCK
d = proj(ledger="- [x] 1. done -- evidence: `pytest -q` 21 passed\n",
         evlog=[dict(OK, cmd="echo hello", tail="hello")])
check("evlog/cited-never-ran-blocks", run(CLOSE, {"cwd": d}), 2)

# 4. cited command ran but FAILED -> BLOCK
d = proj(ledger="- [x] 1. done -- evidence: `pytest -q` all good\n",
         evlog=[{"ts": 1.0, "cmd": "pytest -q", "exit": 1, "tail": "2 failed"}])
check("evlog/cited-but-failed-blocks", run(CLOSE, {"cwd": d}), 2)

# 5. no log file at all (pre-logger project) -> old behavior, allow
d = proj(ledger="- [x] 1. done -- evidence: `pytest -q` 21 passed\n")
check("evlog/no-log-failopen", run(CLOSE, {"cwd": d}), 0)

# 6. prose-only evidence (no backtick command) -> not machine-checked, allow
d = proj(ledger="- [x] 1. done -- evidence: screenshot at docs/x.png\n",
         evlog=[dict(OK, cmd="echo hi", tail="hi")])
check("evlog/prose-evidence-unchecked", run(CLOSE, {"cwd": d}), 0)

# 7. acceptance backtick BEFORE the evidence marker is not a citation
d = proj(ledger="- [x] 1. thing — acceptance: `make test` -- evidence: "
                "ran the suite, 40 green\n",
         evlog=[dict(OK, cmd="echo unrelated", tail="")])
check("evlog/acceptance-part-not-cited", run(CLOSE, {"cwd": d}), 0)

# ---- #2 replayable acceptance (REPLAY: on) ----
# 1. replay armed, cited acceptance passes when re-run -> allow
d = proj(ledger="REPLAY: on\n- [x] 1. done -- evidence: `true` clean exit\n",
         evlog=[dict(OK, cmd="true", tail="")])
check("replay/pass-allows", run(CLOSE, {"cwd": d}), 0)

# 2. replay armed, cited command now fails -> BLOCK (regression caught)
d = proj(ledger="REPLAY: on\n- [x] 1. done -- evidence: `false` ok\n",
         evlog=[dict(OK, cmd="false", tail="")])
check("replay/fail-blocks", run(CLOSE, {"cwd": d}), 2)

# 3. no REPLAY line -> no replay (the same failing card passes the stop)
d = proj(ledger="- [x] 1. done -- evidence: `false` ok\n",
         evlog=[dict(OK, cmd="false", tail="")])
check("replay/off-by-default", run(CLOSE, {"cwd": d}), 0)

# ---- #4 judgment-tagged escalation ----
def seed(sid, model):
    subprocess.run([sys.executable, INJ], input=json.dumps(
        {"cwd": tempfile.mkdtemp(prefix="fbseed_"), "session_id": sid,
         "model": model}), capture_output=True, text=True)

RUN_TAG = "%d" % (time.time() * 1000)
SID = "fbhard-sonnet-" + RUN_TAG
seed(SID, "claude-sonnet-5")

# 1. untagged spawn above ceiling -> still BLOCKED
d = proj(ledger="- [ ] 1. card\n")
check("judge/untagged-up-blocks", run(SPAWN, {"cwd": d, "session_id": SID,
      "tool_name": "Agent", "tool_input": {"prompt": SMALL, "model": "opus"}}), 2)

# 2. [FABLE:VERIFY]-tagged spawn ONE tier up -> allowed
d = proj(ledger="- [ ] 1. card\n")
check("judge/tagged-one-up-allows", run(SPAWN, {"cwd": d, "session_id": SID,
      "tool_name": "Agent",
      "tool_input": {"prompt": "[FABLE:VERIFY] " + SMALL, "model": "opus"}}), 0)

# 3. tagged but TWO tiers up (sonnet -> fable) -> still BLOCKED
d = proj(ledger="- [ ] 1. card\n")
check("judge/tagged-two-up-blocks", run(SPAWN, {"cwd": d, "session_id": SID,
      "tool_name": "Agent",
      "tool_input": {"prompt": "[FABLE:PLAN] " + SMALL, "model": "fable"}}), 2)

# 4. FABLE_JUDGMENT_ESCALATION=off restores the strict ceiling
d = proj(ledger="- [ ] 1. card\n")
check("judge/env-off-strict", run(SPAWN, {"cwd": d, "session_id": SID,
      "tool_name": "Agent",
      "tool_input": {"prompt": "[FABLE:VERIFY] " + SMALL, "model": "opus"}},
      env={"FABLE_JUDGMENT_ESCALATION": "off"}), 2)

# 5. [FABLE:VERIFY] big spawn is exempt from the design gate (no open cards)
d = proj(ledger="- [x] 1. done -- evidence: 21/21 green\n")
check("judge/verify-exempt-design-gate", run(SPAWN, {"cwd": d,
      "tool_name": "Agent",
      "tool_input": {"prompt": "[FABLE:VERIFY] " + BIG}}), 0)

# 6. [FABLE:PLAN] does NOT exempt the design gate (planning writes the cards)
d = proj()
check("judge/plan-not-exempt-design-gate", run(SPAWN, {"cwd": d,
      "tool_name": "Agent",
      "tool_input": {"prompt": "[FABLE:PLAN] " + BIG}}), 2)

# ---- #5 MODE: light (triage) ----
# 1. light mode: open cards do not block the stop
d = proj(ledger="MODE: light\n- [ ] 1. open card\n")
check("light/open-cards-dont-block", run(CLOSE, {"cwd": d}), 0)

# 2. light mode: evidence-on-close still enforced
d = proj(ledger="MODE: light\n- [x] 1. done\n")
check("light/evidence-still-enforced", run(CLOSE, {"cwd": d}), 2)

# 3. light mode: design gate off (big spawn without open cards allowed)
d = proj(ledger="MODE: light\n")
check("light/design-gate-off", run(SPAWN, {"cwd": d, "tool_name": "Agent",
      "tool_input": {"prompt": BIG}}), 0)

# 4. light mode: model ceiling STAYS armed
d = proj(ledger="MODE: light\n- [ ] 1. card\n")
check("light/ceiling-stays", run(SPAWN, {"cwd": d, "session_id": SID,
      "tool_name": "Agent", "tool_input": {"prompt": SMALL, "model": "fable"}}), 2)

# 5. full mode unaffected (regression)
d = proj(ledger="MODE: full\n- [ ] 1. open card\n")
check("light/full-still-blocks", run(CLOSE, {"cwd": d}), 2)

# ---- #6 structural fail-streak ----
FAIL_RESP = {"stdout": "", "stderr": "boom", "exitCode": 1}
OK_RESP = {"stdout": "ok", "stderr": "", "exitCode": 0}

def hit(d, sid, resp):
    return run_out(STREAK, {"cwd": d, "session_id": sid, "tool_name": "Bash",
                            "tool_input": {"command": "make test"},
                            "tool_response": resp})

# 1. failures 1-5: exit 0 (advisory at 3); failure 6+: exit 2 (structural)
d = proj(ledger="- [ ] 1. card\n")
sid = "fbhard-streak-1-" + RUN_TAG
results = [hit(d, sid, FAIL_RESP) for _ in range(7)]
check("streak6/advisory-under-6", all(rc == 0 for rc, _, _ in results[:5]), True)
check("streak6/hard-at-6", results[5][0], 2)
check("streak6/stays-hard-past-6", results[6][0], 2)
check("streak6/demands-tried-note", "-- tried:" in results[5][2], True)

# 2. writing a `-- tried:` distillation into the ledger resets the streak
with open(os.path.join(d, ".fable", "LEDGER.md"), "a") as f:
    f.write("- [ ] 1b. card -- tried: ruled out cache; test asserts wrong port\n")
rc, _, _ = hit(d, sid, FAIL_RESP)
check("streak6/tried-note-resets", rc, 0)

# 3. success still resets (regression)
sid2 = "fbhard-streak-2-" + RUN_TAG
d2 = proj(ledger="- [ ] 1. card\n")
for _ in range(6):
    hit(d2, sid2, FAIL_RESP)
hit(d2, sid2, OK_RESP)
rc, _, _ = hit(d2, sid2, FAIL_RESP)
check("streak6/success-resets", rc, 0)

for d in tmps:
    shutil.rmtree(d, ignore_errors=True)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
