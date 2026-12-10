# Universal application control and automatic resource control

Two subsystems added on top of the pipeline. Both are cross-platform by design and honest about
what is and is not verified.

## 1. Control ladder (`omni/control`) - operate any application

One interface (`observe()` / `act()`), several methods, ordered by reliability:

| Rung | Backend | Platforms | Needs | Cost |
|---|---|---|---|---|
| 0 | `native-open` (launch / open file / URL) | Windows, Linux, macOS | nothing | ~0 |
| 2 | `windows-uia` (UI Automation tree) | Windows | `pip install uiautomation` | low |
| 2 | `linux-atspi` (AT-SPI tree) | Linux | `python3-pyatspi`, accessibility enabled | low |
| 3 | `vision` (screenshot + vision model) | any with a display | `pip install mss pyautogui`, `OMNI_VISION_MODEL` | high (model in RAM) |

How a step runs (`ControlLadder.execute`):
1. **Safety gate** - destructive targets (delete, send, pay, ...) need confirmation; default is deny.
2. **Method choice** - backends are ranked by learned success for *this app and action* (Beta counts,
   persisted in `~/.cache/omni/control/method_stats.json`), with rung priors before any data.
   Expensive backends sink when memory pressure or battery is bad, and a backend that needs more
   RAM than is free becomes a last resort.
3. **Act, observe, verify** - an action counts only if a post-condition holds (element present, typed
   value visible, window appeared, or the UI/screen state changed). A click that "succeeded" but
   changed nothing is a failure.
4. **Retry, then escalate** to the next rung. Outcomes update the stats.

`ControlAgent` adds the autonomous loop: observe -> model proposes ONE action -> ladder executes and
verifies -> repeat until the model says done, a step fails repeatedly, an action repeats, or a
confirmation is needed. Screen text is treated as untrusted data: targets must exist on screen, and
instructions found on screen are never followed.

```
python -m omni.main control backends          # which rungs are usable on this machine
python -m omni.main control observe --app notepad
python -m omni.main control act open --target notepad
python -m omni.main control act type --target "Text editor" --text "hello" --app notepad
python -m omni.main control stats             # learned per-app coverage (paper metric)
python -m omni.main control run "open notepad and type hello" --model qwen3:4b
```

### Waiting for the effect
After acting, the ladder polls (default every 0.2 s, up to ~2 s and 12 looks) until the post-condition
holds, instead of looking once after a fixed pause. A quick app is verified on the first look; a slow
or animated one (a menu fading in) is still caught. The action itself is never re-sent while waiting.
Tune with `verify_timeout_s`, `poll_s`, `max_polls`.

### Retry policy: never repeat what is unsafe to repeat
If an action was performed but its effect cannot be verified, OMNI does **not** send it again and does
not hand it to another method when repeating is unsafe (`key`, `click`, `open`, and `type` in insert
mode). It re-checks once after a longer pause (slow UI), then reports `uncertain: true`. An uncertain
step is not counted for or against the method. Idempotent actions (`focus`, `type --replace`, `scroll`)
still retry and escalate. `ControlLadder(allow_unsafe_retry=True)` restores retry-everything for
experiments that compare the two policies.

### Popups and dialogs
Menus, flyouts and dialogs are separate top-level windows. The Windows backend observes the app's main
window plus every other top-level window of the same process, so an open menu is visible (and its
items clickable) while windows of other processes are never included.

### Observation budget (Windows UI Automation)
Reading a window costs cross-process calls per element, so each observation has a budget: at most 500
nodes visited, 150 interactive elements (buttons, menu items, edit fields, tabs) and 50 others (text,
images). Scrollbar parts and labels that merely repeat their parent's name are dropped. If anything is
cut off the observation says so (`truncated`), and per-role counts of every visited node are part of the
change fingerprint, so a menu appearing is detected even when the printed list is truncated. A real
Notepad exposes its File menu inside the main window's tree (same process, about five levels down); an
earlier fixed cap of 120 elements cut that menu off.

### What is verified vs. not
* Verified by unit tests (scripted backends): ordering, learning, escalation, verification of silent
  failures, resource-aware ordering, confirmation gating, agent loop, injection handling, DPI conversion.
* **NOT executed in development** (no desktop in the sandbox): the real `windows-uia`, `linux-atspi`
  and `vision` backends and real window listing. Run the smoke commands above on each OS and report
  failures; expect small API fixes. The ladder will fall back to other rungs meanwhile.
* "Any application" is a goal measured by coverage (`control stats`), not a guarantee: apps that
  expose no accessibility tree and defeat the vision model, elevated windows, and secure/banking apps
  will fail. Android needs an AccessibilityService app and is not included.

## 2. Resource controller (`omni/resources`) - priorities, CPU, memory

Sense -> decide -> actuate -> verify, for OMNI's *own* work (its child processes and local model
servers such as Ollama). It never touches other users' or unrelated processes.

* **Actuation** (`ProcessActuator`, psutil): Linux nice / ionice / CPU affinity; Windows priority
  classes / IO priority / affinity. Every change is read back from the OS; only a matching read-back
  counts as applied. `restore()` undoes changes.
  * Unprivileged Linux can lower priority but cannot raise it back; restore then reports failure
    honestly. Windows priority classes are reversible.
* **Profiles**: `boost` (user waiting), `balanced`, `throttle` (yield to foreground apps), `eco`
  (low battery).
* **Decision** (`RuleController`, `SafeSelector`): transparent thresholds are the baseline. A KRLS
  model per profile may take over only after enough applied observations, never violates the
  **shield** (never throttle work the user waits on; never boost under memory pressure; eco only on
  low battery), keeps exploring the rules at rate epsilon, and **falls back to the rules** if its
  measured reward is worse.
* **Reward** (`scheduler_reward`): CPU responsiveness probe + memory headroom (+ a smaller share of
  the task outcome). Weights are design constants, not tuned.
* **Learning only from applied decisions.** The old pipeline trained the scheduler on task rewards
  even when its action was never applied (dry-run default) - a credit-assignment bug.
* **Hard memory budget** (`HardMemoryBudget`): the paper's rule `max(floor, B0 (1 - 0.55 rho))`
  capped by real available RAM minus a reserve. `admit()` evicts least-used models, or refuses.
  The pipeline downgrades to a smaller model if needed and records `memory_admission`; if nothing
  fits it runs but flags "over budget" (a stricter refuse-the-task policy is future work).

Enable in the pipeline with `apply_scheduler=True` (or `OMNI_APPLY_SCHEDULER=1`); the default stays
dry-run and then nothing is changed and the scheduler is not trained.

```
python -m omni.main resources status
python -m omni.main resources tick --waiting            # dry-run decision
python -m omni.main resources tick --apply --interactive
python -m omni.main resources watch --apply --interval 5   # Ctrl+C restores
python -m bench.resource_stress --workers 4 --seconds 4 --reps 5   # paired experiment
```

## Limits to state in the paper
* Priority control only: no memory caps on third-party processes, no control of other apps' CPU.
* Android: only app-level control (WorkManager, thread priority, thermal/battery); not implemented here.
* The stress benchmark measures CPU contention on one machine; repeat on every target OS.
