"""Check data/eval/questions_v2_1_test.jsonl against questions_v2_test.jsonl (docs/weekly/w7.md section 10).

    python eval/check_test_v2_1.py

v2.1 test = v2 test with source_ids additions approved by the owner on 1/12/2026 (test-024: + qc3626.d22). Checks:
the v2 file still has its locked sha256; same ids in the same order; every field other than source_ids identical;
v2.1 source_ids a superset of v2 (order of the v2 ids kept); exactly the approved questions differ, with exactly the
approved additions; at most 5 source_ids (PLAN section 6); every line except the changed ones identical byte for
byte. Prints only ids, unit ids and counts (no question or answer text). Exit code 1 on any failure.
"""

import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
V2 = REPO_ROOT / "data" / "eval" / "questions_v2_test.jsonl"
V2_1 = REPO_ROOT / "data" / "eval" / "questions_v2_1_test.jsonl"
V2_SHA256 = "b76ac9f79bd003ff98034877866dbc8b1f9dec48bdbb78e5fd3f2239ed7b6853"  # locked in 3d5ae14 (w6 section 4)
APPROVED = {"test-024": ["qc3626.d22"]}  # owner approval, 1/12/2026
MAX_SOURCES = 5


def check() -> list[str]:
    errors = []
    raw2, raw21 = V2.read_bytes(), V2_1.read_bytes()
    if hashlib.sha256(raw2).hexdigest() != V2_SHA256:
        errors.append("questions_v2_test.jsonl is not the locked v2 file")
    lines2, lines21 = raw2.split(b"\n"), raw21.split(b"\n")
    q2 = [json.loads(line) for line in lines2 if line.strip()]
    q21 = [json.loads(line) for line in lines21 if line.strip()]
    if [q["id"] for q in q2] != [q["id"] for q in q21]:
        errors.append("ids differ or are in another order")
        return errors
    changed = []
    for a, b in zip(q2, q21):
        other_a = {k: v for k, v in a.items() if k != "source_ids"}
        other_b = {k: v for k, v in b.items() if k != "source_ids"}
        if other_a != other_b or list(a) != list(b):
            errors.append(f"{a['id']}: a field other than source_ids differs (or key order)")
        if b["source_ids"][:len(a["source_ids"])] != a["source_ids"]:
            errors.append(f"{a['id']}: v2.1 source_ids do not start with the v2 source_ids")
        if len(b["source_ids"]) > MAX_SOURCES:
            errors.append(f"{a['id']}: more than {MAX_SOURCES} source_ids")
        added = b["source_ids"][len(a["source_ids"]):]
        if added:
            changed.append(a["id"])
            if added != APPROVED.get(a["id"]):
                errors.append(f"{a['id']}: additions {added} not the approved {APPROVED.get(a['id'])}")
    if sorted(changed) != sorted(APPROVED):
        errors.append(f"changed questions {changed} != approved {sorted(APPROVED)}")
    differing_lines = [i for i, (x, y) in enumerate(zip(lines2, lines21)) if x != y]
    if len(lines2) != len(lines21) or len(differing_lines) != len(APPROVED):
        errors.append(f"byte-level: {len(differing_lines)} differing lines, line counts {len(lines2)}/{len(lines21)}")
    print(f"v2 {len(q2)} câu, v2.1 {len(q21)} câu; id trùng thứ tự: có; câu đổi: {changed}; "
          f"dòng khác byte: {len(differing_lines)}")
    for qid in changed:
        b = next(q for q in q21 if q["id"] == qid)
        print(f"  {qid}: source_ids v2.1 = {b['source_ids']}")
    print(f"sha256 v2   {hashlib.sha256(raw2).hexdigest()}")
    print(f"sha256 v2.1 {hashlib.sha256(raw21).hexdigest()}")
    return errors


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    errors = check()
    for e in errors:
        print("LỖI:", e)
    print("ĐẠT" if not errors else f"KHÔNG ĐẠT ({len(errors)} lỗi)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
