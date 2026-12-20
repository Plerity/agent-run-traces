"""Score proposed faults against the ground-truth file.

This is the only module that reads the ground truth. The analysis package does
not import it, is not handed its path, and never sees it.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def load_truth(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def score_findings(findings: Sequence[dict[str, Any]], truth: dict[str, Any]) -> dict[str, Any]:
    """A finding matches a fault when kind and subject are both equal."""
    faults = {(f["kind"], f["subject"]): f for f in truth["faults"]}
    decoys = {(d["false_alarm_kind"], d["subject"]) for d in truth.get("decoys", []) if d.get("false_alarm_kind")}
    proposed = {(f["kind"], f["subject"]): f for f in findings}
    found = [k for k in faults if k in proposed]
    missed = [k for k in faults if k not in proposed]
    false_alarms = [k for k in proposed if k not in faults]
    # Wrong subject for a real fault kind is the more telling kind of false alarm.
    fault_kinds = {k for k, _ in faults}
    return {
        "faults_injected": len(faults),
        "found": len(found),
        "missed": len(missed),
        "false_alarms": len(false_alarms),
        "recall": round(len(found) / len(faults), 3) if faults else None,
        "precision": round(len(found) / len(proposed), 3) if proposed else None,
        "found_detail": [{"kind": k, "subject": s} for k, s in found],
        "missed_detail": [
            {"kind": k, "subject": s, "affected_runs": len(faults[(k, s)].get("affected_runs", []))} for k, s in missed
        ],
        "false_alarm_detail": [
            {"kind": k, "subject": s, "wrong_subject_for_real_kind": k in fault_kinds, "is_listed_decoy": (k, s) in decoys}
            for k, s in false_alarms
        ],
    }
