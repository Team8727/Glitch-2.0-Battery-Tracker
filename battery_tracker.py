#!/usr/bin/env python3
"""Glitch 2.0 battery tracker.

Tracks every 12V AGM robot battery through checkout -> match use ->
check-in -> charge -> IR test, with a transparent health score and hard
retirement rules. Store is a single JSON file meant to live in git (like
Biocore-logs data): the pit laptop owns it during competitions and pushes
after each session; offline edits sync on the next push.

Usage examples:
  ./battery_tracker.py add BMS-01 --purchased 2026-02-01
  ./battery_tracker.py ir BMS-01 --mohm 17.8
  ./battery_tracker.py charge BMS-01 --charger C1
  ./battery_tracker.py checkout BMS-01 --operator jaxon
  ./battery_tracker.py checkin BMS-01 --match "2027ncash Q14" --rested-v 12.7 --min-v 10.9
  ./battery_tracker.py list
  ./battery_tracker.py show BMS-01
  ./battery_tracker.py due
  ./battery_tracker.py export-match "2027ncash Q14"
  ./battery_tracker.py labels --out labels.html
"""
import argparse
import json
import os
import sys
import uuid
from datetime import date, datetime, timezone

STORE_ENV = "BATTERY_STORE"
DEFAULT_STORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "batteries.json")


# ---------------------------------------------------------------- store ----
def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_store(path):
    if not os.path.exists(path):
        return {"batteries": {}, "events": []}
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    data.setdefault("batteries", {})
    data.setdefault("events", [])
    return data


def save_store(path, store):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(store, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def add_event(store, serial, kind, **fields):
    event = {"id": uuid.uuid4().hex[:12], "serial": serial, "type": kind, "ts": now_iso()}
    event.update({k: v for k, v in fields.items() if v is not None})
    store["events"].append(event)
    return event


def battery_events(store, serial):
    return [e for e in store["events"] if e["serial"] == serial]


def current_state(store, serial):
    """Derived state from the last state-changing event."""
    battery = store["batteries"][serial]
    if battery.get("retired"):
        return "retired"
    for event in reversed(battery_events(store, serial)):
        if event["type"] == "checkout":
            return "in-use"
        if event["type"] == "checkin":
            return "needs-charge"
        if event["type"] == "charge":
            return "charged"
    return "needs-charge"  # never charged yet


# --------------------------------------------------------------- scoring ----
def _latest_ir(events):
    values = [e["ir_mohm"] for e in events if e["type"] == "ir_test"]
    return values[-1] if values else None


def _baseline_ir(events):
    values = [e["ir_mohm"] for e in events if e["type"] == "ir_test"]
    return values[0] if values else None


def health_score(store, serial):
    """Transparent 0-100 score. Every penalty is printed by `show`."""
    battery = store["batteries"][serial]
    events = battery_events(store, serial)
    penalties = []
    score = 100.0

    ir = _latest_ir(events)
    baseline = _baseline_ir(events)
    if ir is None:
        penalties.append(("no IR measurement on record", 15.0))
    else:
        if baseline and baseline > 0:
            ratio = ir / baseline
            if ratio > 1.0:
                penalties.append((f"IR rose {ratio:.2f}x vs first measurement ({baseline} -> {ir} mOhm)",
                                  min(50.0, (ratio - 1.0) * 60.0)))
        if ir > 25.0:
            penalties.append((f"IR {ir} mOhm is high in absolute terms (>25)", min(30.0, (ir - 25.0) * 1.5)))

    loaded = [e["min_loaded_v"] for e in events if e.get("min_loaded_v") is not None]
    if loaded:
        worst = min(loaded)
        if worst < 10.5:
            penalties.append((f"worst loaded voltage {worst} V (< 10.5 V)", 20.0 + (10.5 - worst) * 30.0))
        elif worst < 11.5:
            penalties.append((f"worst loaded voltage {worst} V (10.5-11.5 V band)", (11.5 - worst) * 20.0))

    cycles = sum(1 for e in events if e["type"] == "charge")
    if cycles > 150:
        penalties.append((f"{cycles} recorded charges (>150)", min(15.0, (cycles - 150) * 0.2)))

    purchased = battery.get("purchased")
    if purchased:
        age_years = (date.today() - date.fromisoformat(purchased)).days / 365.25
        if age_years > 3.0:
            penalties.append((f"battery is {age_years:.1f} years old (>3)", min(20.0, (age_years - 3.0) * 8.0)))

    for label, pts in penalties:
        score -= pts
    return max(0.0, min(100.0, score)), penalties


def retirement_reasons(store, serial):
    battery = store["batteries"][serial]
    events = battery_events(store, serial)
    reasons = []
    if battery.get("retired"):
        reasons.append("already retired")
    ir = _latest_ir(events)
    baseline = _baseline_ir(events)
    if ir is not None and ir > 60.0:
        reasons.append(f"IR {ir} mOhm exceeds 60 mOhm hard limit")
    if ir is not None and baseline and baseline > 0 and ir / baseline > 2.5:
        reasons.append(f"IR {ir} mOhm is >2.5x its first measurement ({baseline} mOhm)")
    loaded = [e["min_loaded_v"] for e in events if e.get("min_loaded_v") is not None]
    if loaded and sum(1 for v in loaded if v < 9.5) >= 2:
        reasons.append("loaded voltage below 9.5 V in two recorded matches")
    score, _ = health_score(store, serial)
    purchased = battery.get("purchased")
    if purchased:
        age_years = (date.today() - date.fromisoformat(purchased)).days / 365.25
        if age_years > 5.0 and score < 40.0:
            reasons.append(f"over 5 years old with health score {score:.0f}")
    return reasons


def ir_test_due(store, serial, max_age_days=30):
    events = [e for e in battery_events(store, serial) if e["type"] == "ir_test"]
    if not events:
        return True
    last = datetime.fromisoformat(events[-1]["ts"])
    return (datetime.now(timezone.utc) - last).days >= max_age_days


def match_battery(store, match_label):
    """Battery serial used for a match label (for parser correlation)."""
    for event in reversed(store["events"]):
        if event["type"] == "checkin" and event.get("match") == match_label:
            return event["serial"]
    return None


# ------------------------------------------------------------------ CLI ----
def require_battery(store, serial):
    if serial not in store["batteries"]:
        sys.exit(f"error: unknown battery {serial!r} (add it first)")


def cmd_add(args, store):
    serial = args.serial
    if serial in store["batteries"]:
        sys.exit(f"error: battery {serial} already exists")
    store["batteries"][serial] = {
        "label": serial,
        "purchased": args.purchased,
        "retired": False,
        "created_at": now_iso(),
        "notes": args.notes or "",
    }
    add_event(store, serial, "added", purchased=args.purchased)
    print(f"added {serial} (state: needs-charge; record an IR test, then charge)")


def cmd_ir(args, store):
    require_battery(store, args.serial)
    add_event(store, args.serial, "ir_test", ir_mohm=args.mohm, tester=args.operator)
    print(f"{args.serial}: IR {args.mohm} mOhm recorded")


def cmd_charge(args, store):
    require_battery(store, args.serial)
    state = current_state(store, args.serial)
    if state == "retired":
        sys.exit(f"error: {args.serial} is retired")
    add_event(store, args.serial, "charge", charger=args.charger, operator=args.operator)
    print(f"{args.serial}: charged on {args.charger or 'charger ?'} (state: charged)")


def cmd_checkout(args, store):
    require_battery(store, args.serial)
    state = current_state(store, args.serial)
    if state == "retired":
        sys.exit(f"error: {args.serial} is retired")
    if state != "charged":
        print(f"warning: checking out {args.serial} from state {state!r} (charge it first if this is a match battery)",
              file=sys.stderr)
    add_event(store, args.serial, "checkout", operator=args.operator, match=args.match)
    print(f"{args.serial}: checked out (state: in-use)")


def cmd_checkin(args, store):
    require_battery(store, args.serial)
    add_event(store, args.serial, "checkin", match=args.match, rested_v=args.rested_v,
              min_loaded_v=args.min_v, operator=args.operator)
    print(f"{args.serial}: checked in (state: needs-charge)")
    reasons = retirement_reasons(store, args.serial)
    if reasons:
        print(f"  RETIREMENT CHECK: {args.serial} now meets retirement criteria:")
        for r in reasons:
            print(f"    - {r}")
        print("  Run `retire` if the pit lead confirms.")


def cmd_retire(args, store):
    require_battery(store, args.serial)
    store["batteries"][args.serial]["retired"] = True
    add_event(store, args.serial, "retired", operator=args.operator, reason=args.reason)
    print(f"{args.serial}: retired. Remove from the charged-battery pool and tag the case.")


def cmd_list(args, store):
    serials = sorted(store["batteries"])
    if args.available:
        serials = [s for s in serials if current_state(store, s) == "charged"]
    elif args.due:
        serials = [s for s in serials if current_state(store, s) != "retired" and ir_test_due(store, s)]
    rows = []
    for serial in serials:
        score, penalties = health_score(store, serial)
        events = battery_events(store, serial)
        cycles = sum(1 for e in events if e["type"] == "charge")
        rows.append((serial, current_state(store, serial), score, _latest_ir(events), cycles, len(penalties)))
    if args.sort == "score":
        rows.sort(key=lambda r: r[2])
    print(f"{'SERIAL':<12} {'STATE':<14} {'SCORE':>5} {'IR mOhm':>8} {'CHGS':>5}")
    for serial, state, score, ir, cycles, _ in rows:
        print(f"{serial:<12} {state:<14} {score:5.0f} {ir if ir is not None else '-':>8} {cycles:>5}")
    if not rows:
        print("(none)")


def cmd_show(args, store):
    require_battery(store, args.serial)
    serial = args.serial
    battery = store["batteries"][serial]
    score, penalties = health_score(store, serial)
    print(f"{serial}  purchased={battery.get('purchased') or '?'}  state={current_state(store, serial)}")
    print(f"health score: {score:.0f}/100")
    for label, pts in penalties:
        print(f"  -{pts:.0f}  {label}")
    reasons = retirement_reasons(store, serial)
    if reasons:
        print("retirement criteria met:")
        for r in reasons:
            print(f"  * {r}")
    print("history (oldest first):")
    for e in battery_events(store, serial):
        bits = []
        for key in ("match", "ir_mohm", "min_loaded_v", "rested_v", "charger", "operator"):
            if e.get(key) is not None:
                bits.append(f"{key}={e[key]}")
        print(f"  {e['ts'][:19]}  {e['type']:<9} {' '.join(bits)}")


def cmd_export_match(args, store):
    serial = match_battery(store, args.match)
    if serial is None:
        print(json.dumps({"match": args.match, "battery": None}))
    else:
        print(json.dumps({"match": args.match, "battery": serial,
                          "battery_health_score": round(health_score(store, serial)[0])}))


def cmd_csv(args, store):
    import csv
    writer = csv.writer(sys.stdout)
    writer.writerow(["serial", "state", "health_score", "latest_ir_mohm", "charges",
                     "matches_used", "worst_loaded_v", "purchased"])
    for serial in sorted(store["batteries"]):
        events = battery_events(store, serial)
        loaded = [e["min_loaded_v"] for e in events if e.get("min_loaded_v") is not None]
        writer.writerow([
            serial, current_state(store, serial), round(health_score(store, serial)[0]),
            _latest_ir(events) or "", sum(1 for e in events if e["type"] == "charge"),
            sum(1 for e in events if e["type"] == "checkin" and e.get("match")),
            min(loaded) if loaded else "", store["batteries"][serial].get("purchased") or "",
        ])


def cmd_labels(args, store):
    rows = []
    for serial in sorted(store["batteries"]):
        b = store["batteries"][serial]
        rows.append(
            f'<div class="label"><div class="serial">{serial}</div>'
            f'<div>purchased: {b.get("purchased") or "__________"}</div>'
            f'<div>IR (mOhm): ________  date: __________</div>'
            f'<div>charger: ___________  by: ____________</div></div>'
        )
    html = ("<!doctype html><meta charset=utf-8><title>Battery labels</title>"
            "<style>body{font-family:sans-serif}.label{border:2px solid #111;"
            "width:320px;padding:12px;margin:8px;display:inline-block}"
            ".serial{font-size:28px;font-weight:bold}</style>"
            "<h1>Glitch 2.0 battery labels</h1>" + "\n".join(rows))
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(html)
    print(f"wrote {args.out} ({len(rows)} labels) — print, cut, tape on battery cases")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Glitch 2.0 battery tracker")
    parser.add_argument("--store", default=os.environ.get(STORE_ENV, DEFAULT_STORE),
                        help="path to batteries.json (default: data/batteries.json or $BATTERY_STORE)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add", help="register a new battery")
    p.add_argument("serial")
    p.add_argument("--purchased", help="YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(fn=cmd_add)

    p = sub.add_parser("ir", help="record an internal-resistance test")
    p.add_argument("serial")
    p.add_argument("--mohm", type=float, required=True)
    p.add_argument("--operator")
    p.set_defaults(fn=cmd_ir)

    p = sub.add_parser("charge", help="record a charge (marks battery charged)")
    p.add_argument("serial")
    p.add_argument("--charger")
    p.add_argument("--operator")
    p.set_defaults(fn=cmd_charge)

    p = sub.add_parser("checkout", help="take a battery into use")
    p.add_argument("serial")
    p.add_argument("--operator")
    p.add_argument("--match")
    p.set_defaults(fn=cmd_checkout)

    p = sub.add_parser("checkin", help="return a battery after use")
    p.add_argument("serial")
    p.add_argument("--match", help='match label, e.g. "2027ncash Q14"')
    p.add_argument("--rested-v", type=float, help="resting voltage after the match")
    p.add_argument("--min-v", type=float, help="lowest voltage seen under load in the match")
    p.add_argument("--operator")
    p.set_defaults(fn=cmd_checkin)

    p = sub.add_parser("retire", help="retire a battery permanently")
    p.add_argument("serial")
    p.add_argument("--reason")
    p.add_argument("--operator")
    p.set_defaults(fn=cmd_retire)

    p = sub.add_parser("list", help="list batteries with state and health score")
    p.add_argument("--available", action="store_true", help="only charged batteries ready to race")
    p.add_argument("--due", action="store_true", help="only batteries due an IR test (>30 days)")
    p.add_argument("--sort", choices=["serial", "score"], default="serial")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("show", help="full history and scoring detail for one battery")
    p.add_argument("serial")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("export-match", help="which battery powered a match (for log correlation)")
    p.add_argument("match")
    p.set_defaults(fn=cmd_export_match)

    p = sub.add_parser("csv", help="export the fleet table as CSV")
    p.set_defaults(fn=cmd_csv)

    p = sub.add_parser("labels", help="generate a printable label sheet (HTML)")
    p.add_argument("--out", default="labels.html")
    p.set_defaults(fn=cmd_labels)

    args = parser.parse_args(argv)
    store = load_store(args.store)
    args.fn(args, store)
    save_store(args.store, store)
    return 0


if __name__ == "__main__":
    sys.exit(main())
