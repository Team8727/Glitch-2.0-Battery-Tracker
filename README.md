# Glitch 2.0 — Battery Tracker

Digital lifecycle tracking for the team's 12 V AGM robot batteries:
checkout → match use → check-in → charge → internal-resistance (IR) test,
with a transparent health score and hard retirement rules.

The store is a single JSON file (`data/batteries.json`) committed to this
repo, same pattern as Biocore-logs data. **One pit laptop owns the store
during competitions**; push after each meeting/match session. Offline edits
sync on the next push (resolve conflicts by keeping both event lists —
events are append-only and keyed by UUID).

## Quick start

```sh
python3 battery_tracker.py add BMS-01 --purchased 2026-02-01
python3 battery_tracker.py ir BMS-01 --mohm 17.8        # after first charge
python3 battery_tracker.py charge BMS-01 --charger C1
python3 battery_tracker.py list --available            # charged and ready
python3 battery_tracker.py labels --out labels.html    # print case labels
```

## Match-day routine (5 minutes, pit crew)

1. Before the match: `checkout BMS-xx` for the battery going in the robot.
2. After the match: `checkin BMS-xx --match "2027ncash Q14" --rested-v 12.7 --min-v 10.9`
   - `--min-v` is the lowest voltage seen under load (from the match WPILog
     via Biocore-logs, or the DS voltage trace).
3. Put it straight on a charger: `charge BMS-xx --charger C1`.
4. Never race a battery whose state is not `charged`.
5. `export-match "2027ncash Q14"` tells the log pipeline which battery
   powered that match — sag events in the parser can then be blamed on the
   right battery with evidence, not vibes.

## Health score and retirement

Score starts at 100; every deduction is printed by `show`. Deductions:
no IR on record −15; IR rising vs. first measurement; IR >25 mΩ absolute;
worst loaded voltage in the 10.5–11.5 V band (scaled) or below 10.5 V
(bigger); >150 recorded charges; age over 3 years.

**Retire a battery when any hard rule fires** (`show` lists them):
IR > 60 mΩ, IR > 2.5× its first measurement, loaded voltage < 9.5 V in two
recorded matches, or over 5 years old with score < 40. Retired batteries
leave the charged pool immediately and get tagged on the case.

Healthy AGM robot batteries typically measure ~15–25 mΩ. The *trend* on the
same battery matters more than any single reading — always record the first
measurement when a battery is new.

## Shop routine (weekly)

- `list --due` — IR-test anything not measured in 30 days (5 min/battery).
- `list --available` — confirm the charged pool for the next meeting.
- Top off every battery monthly in storage; a rested voltage under ~12.4 V
  in storage means charge it now, AGM batteries self-discharge and sulfate
  if left flat.
- Push this repo after the session.

## Tests

```sh
python3 -m unittest
```

## Roadmap (not built yet)

- Discord slash commands in glitch-2.0-discord-bot (`/battery checkin ...`)
  reading/writing this store through the server.
- Match-report bot cross-reference: embed shows "Battery BMS-03 (score 91)"
  and flags matches where score < 70 batteries were raced.
- Charge-station sheet: batteries sorted by score, printed for the pit wall.
