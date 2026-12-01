"""Build the v2 question files: v1 records byte for byte, then the 30 new questions of the v2 draft.

Run from the repo root:  python eval/convert_questions_v2.py

Reads data/eval/drafts/cau_hoi_v2.xlsx, sheets "test" (test-021..028) and "dev" (dev-g001..g022); columns id, type,
delegated, question, answer, source_ids, ref_points, ghi_chu (y_tuong, duyet, ghi_chu_duyet are ignored). The new
questions get origin "generated" (written by Claude (Project) on the owner's decision; PLAN #10, 1/12/2026).
Writes data/eval/questions_v2_test.jsonl = questions_v1_test.jsonl + 8 new lines and questions_v2_dev.jsonl =
questions_v1_dev.jsonl + 22 new lines; the v1 files are only read, and each v2 file starts with the exact bytes of
its v1 file (checked). Test-split rule: prints counts and ids only.
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from eval.convert_questions import KEY_ORDER, read_xlsx, records_from_sheet  # noqa: E402

import json  # noqa: E402

XLSX_PATH = REPO_ROOT / "data" / "eval" / "drafts" / "cau_hoi_v2.xlsx"
EVAL_DIR = REPO_ROOT / "data" / "eval"
EXPECTED = {"test": [f"test-{n:03d}" for n in range(21, 29)], "dev": [f"dev-g{n:03d}" for n in range(1, 23)]}


def new_records(sheets: dict, split: str) -> list[dict]:
    records = records_from_sheet(sheets[split], split)
    for record in records:
        record["origin"] = "generated"
    ids = [r["id"] for r in records]
    if ids != EXPECTED[split]:
        raise ValueError(f"sheet {split!r}: ids {ids} differ from the expected {EXPECTED[split]}")
    return [{k: r[k] for k in KEY_ORDER} for r in records]


def build(split: str, records: list[dict]) -> bytes:
    v1 = (EVAL_DIR / f"questions_v1_{split}.jsonl").read_bytes()
    if not v1.endswith(b"\n"):
        raise ValueError(f"questions_v1_{split}.jsonl does not end with a newline")
    v1_ids = {json.loads(line)["id"] for line in v1.decode("utf-8").splitlines() if line.strip()}
    clash = v1_ids & {r["id"] for r in records}
    if clash:
        raise ValueError(f"ids already in v1: {sorted(clash)}")
    new = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8")
    return v1 + new


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sheets = read_xlsx(XLSX_PATH)
    for split in ("test", "dev"):
        records = new_records(sheets, split)
        data = build(split, records)
        out = EVAL_DIR / f"questions_v2_{split}.jsonl"
        out.write_bytes(data)
        v1_len = len((EVAL_DIR / f"questions_v1_{split}.jsonl").read_bytes())
        assert out.read_bytes()[:v1_len] == (EVAL_DIR / f"questions_v1_{split}.jsonl").read_bytes()
        total = sum(1 for line in data.decode("utf-8").splitlines() if line.strip())
        print(f"{out.relative_to(REPO_ROOT).as_posix()}: {total} câu (v1 giữ nguyên {v1_len} byte + "
              f"{len(records)} câu mới: {records[0]['id']}…{records[-1]['id']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
