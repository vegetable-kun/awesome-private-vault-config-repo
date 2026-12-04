---
name: subprocess-lifecycle-supervision
version: 1.0.0
author: Hermes Agent
license: MIT
description: Use when a spawned daemon needs idle reaping or cleanup.
metadata:
  hermes:
    tags: [process, lifecycle, wrapper, daemon, idle-timeout, devops]
    related_skills: [hermes-gateway-config, server-disk-hygiene]
---

# Subprocess lifecycle supervision

Add idle auto-shutdown, monitoring or guaranteed cleanup to a process that a
host application spawns, **without editing the host's source**. The host keeps
calling the same path; a wrapper sits there and owns the real child plus a
monitor.

## When to use

- A host app spawns a long-lived child (browser engine, model server, DB) that
does not exit on its own.
- You need idle reaping, a health monitor, or cleanup that must not leak.
- Patching the host's provider source is undesirable or impossible.

## Procedure

### 1. Probe read-only first

```bash
ss -lntup | grep :<PORT>          # is the port already taken, and by what
dnsmasq --version 2>/dev/null; free -m | head -2
```

Then read the host's spawn call site to learn the **exact argv and env** it
passes. The wrapper must forward argv verbatim or the host's readiness probe
fails.

### 2. Insert the wrapper at the path the host expects

```bash
sudo mv /usr/local/bin/foo /usr/local/bin/foo.real
# write the wrapper to your home dir first, then:
sudo cp ~/wrapper.py /usr/local/bin/foo && sudo chmod +x /usr/local/bin/foo
```

Writing straight into `/usr/local/bin` is refused (permission denied) — stage in
the home directory and `sudo cp`.

Wrapper shape: `Popen([REAL] + argv[1:])` → `Popen(monitor, env=...)` →
`child.wait()` → `finally: terminate monitor, escalate to kill after 5s`.
Starter files: `templates/wrapper.py`, `templates/idle_reaper.py`.

### 3. Hand off PIDs through the environment, never `pgrep`

Inject `FOO_WRAPPER_PID` (the wrapper) and `FOO_PID` (the child) into the
monitor's env.

`pgrep -f "foo serve"` matches **any** process whose command line contains that
string — the wrapper, the monitor, the test harness, the shell running it. It
returns the wrong PID and the kill lands on the wrong process. When discovery is
unavoidable, scan `/proc` and compare `argv[0]` realpath **and** `argv[1]`
exactly, skipping self and the wrapper PID.

### 4. Poll at two frequencies

| Check | Interval | Why |
|---|---|---|
| Parent liveness | ~5 s | a monitor asleep 300 s will not notice a killed parent for 5 minutes; the orphan survives the whole sleep |
| Activity probe | ~300 s | the probe is expensive; do not run it every tick |

On parent death: kill the child, then exit. This is the path that covers
`SIGKILL`, which skips the wrapper's `finally`.

### 5. Idle detection must ignore placeholders

"Does the endpoint list any session/page" is **always true** when the child opens
a placeholder (`about:blank`) at startup, so the timeout never fires. Count only
real entries — non-`about:` URLs, non-empty session names.

### 6. Make every timeout env-overridable

`IDLE_TIMEOUT`, `CHECK_INTERVAL`, `PROBE_INTERVAL`, `PORT` — read from env with
production defaults. A 30-minute path must be testable in 20 seconds.

### 7. Verify with three tests

| Test | Command | Expected |
|---|---|---|
| Parent `SIGKILL` | `kill -9 <wrapper>` | monitor notices ≤5 s, kills child, exits |
| Child `SIGTERM` | `kill -TERM <child>` | wrapper's `finally` kills monitor |
| Idle timeout | start with a short env timeout | fires at the threshold, all exit |

After each: `ps -eo pid,cmd | grep foo | grep -v grep` must print nothing.

## Pitfalls

- `finally` does not run on `SIGKILL` — never rely on it alone; the monitor's
  own parent-watch is what makes the orphan path safe.
- Keep the match string out of the test harness's own command line, or the
  harness matches itself (see the `pgrep` rule).
- Cover both escalation paths: `terminate()` then `kill()` in the wrapper, and
  self-exit on parent death in the monitor.

## Standing rules for this user

- For host-level changes, present the step table — step / content / who does it
  / risk — and get approval **before the first mutating command**. Read-only
  probes before that are fine; installing packages is not.
- State the rollback in the plan, and say explicitly what stays untouched.
