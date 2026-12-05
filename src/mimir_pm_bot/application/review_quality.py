"""PR evidence indexing and validation of reviewer-supplied locations."""

import json
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$")
Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
LIMITATION_TEXT = {
    "binary": "فایل باینری است.",
    "patch unavailable": "متن تغییرات در دسترس نبود.",
    "incomplete or invalid patch": "متن تغییرات ناقص یا نامعتبر بود.",
    "partial patch": "بخشی از تغییرات در دسترس نبود.",
}


class Hunk(BaseModel):
    header: str
    removed: list[int]
    added: list[int]


class ChangedFile(BaseModel):
    before: str | None
    after: str | None
    hunks: list[Hunk]
    limitation: str | None = None


def index_file(file: Mapping[str, object]) -> ChangedFile:
    name = str(file["filename"])
    entry = ChangedFile(
        before=None
        if file.get("status") == "added"
        else str(file.get("previous_filename") or name),
        after=None if file.get("status") == "removed" else name,
        hunks=[],
    )
    patch = file.get("patch")
    if not isinstance(patch, str) or not patch:
        entry.limitation = "binary" if file.get("binary") is True else "patch unavailable"
        return entry
    lines = iter(patch.split("\n"))
    line = next(lines, None)
    while line is not None:
        if line == "":
            line = next(lines, None)
            continue
        if line.startswith("Binary files ") or line == "GIT binary patch":
            entry.limitation = "binary"
            return entry
        header = HEADER.fullmatch(line)
        if not header:
            entry.limitation = "incomplete or invalid patch"
            return entry
        left, right = int(header[1]), int(header[3])
        end_left = left + int(header[2] or 1)
        end_right = right + int(header[4] or 1)
        hunk = Hunk(header=line, removed=[], added=[])
        line = next(lines, None)
        while line is not None and not line.startswith("@@"):
            if line.startswith("-"):
                hunk.removed.append(left)
                left += 1
            elif line.startswith("+"):
                hunk.added.append(right)
                right += 1
            elif line.startswith(" "):
                left += 1
                right += 1
            elif line not in ("", r"\ No newline at end of file"):
                entry.limitation = "incomplete or invalid patch"
                return entry
            line = next(lines, None)
        if (left, right) != (end_left, end_right):
            entry.limitation = "incomplete or invalid patch"
            return entry
        entry.hunks.append(hunk)
    for count, actual in (
        ("additions", sum(len(h.added) for h in entry.hunks)),
        ("deletions", sum(len(h.removed) for h in entry.hunks)),
    ):
        if isinstance(file.get(count), int) and file[count] != actual:
            entry.limitation = "partial patch"
    return entry


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    file: Nonempty
    side: Literal["base", "head"]
    line: int | None = Field(default=None, gt=0)
    hunk: Nonempty | None = None
    claim: Nonempty
    evidence: Nonempty
    condition: Nonempty
    impact: Nonempty


class ReviewReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    findings: list[Finding]
    limitations: list[Nonempty]


class InvalidReport(ValueError):
    """No usable report after the single correction."""


def render_report(raw: str, files: Sequence[ChangedFile], complete: bool) -> str:
    """Validate finding locations and format the result for the review reader."""
    report = ReviewReport.model_validate_json(raw)
    limitations = list(report.limitations)
    if not complete:
        limitations.append("فهرست فایل‌های تغییرکرده ناقص است.")
    locations: dict[tuple[str, str, int | str], str] = {}
    for entry in files:
        if entry.limitation:
            reason = LIMITATION_TEXT.get(entry.limitation, entry.limitation)
            limitations.append(f"`{entry.after or entry.before}` · {reason}")
        for hunk in entry.hunks:
            for path, side, lines in (
                (entry.before, "base", hunk.removed),
                (entry.after, "head", hunk.added),
            ):
                if path and lines:
                    first, last = lines[0], lines[-1]
                    locations[path, side, hunk.header] = (
                        str(first) if first == last else f"{first}–{last}"
                    )
                    locations.update(((path, side, n), str(n)) for n in lines)
    findings = []
    seen = set()
    for f in report.findings:
        if (f.line is None) == (f.hunk is None):
            raise ValueError("Supply exactly one location")
        loc = (f.file, f.side, f.line or f.hunk or "")
        if loc not in locations:
            raise ValueError("Invalid changed-line location")
        key = (*loc, " ".join(f.claim.casefold().split()))
        if key in seen:
            continue
        seen.add(key)
        side_note = " (نسخهٔ قبل)" if f.side == "base" else ""
        findings.append(
            f"**{f.claim}**\n\n"
            f"- **اثر** · {f.impact}\n"
            f"- **شاهد** · {f.evidence}\n"
            f"- **شرط وقوع** · {f.condition}\n"
            f"- **محل تغییر** · `{f.file}:{locations[loc]}`{side_note}"
        )
    if findings:
        summary = f"{len(findings)} ایراد تأیید شد."
    elif limitations:
        summary = "در بخش‌های بررسی‌شده ایرادی تأیید نشد."
    else:
        summary = "بررسی کامل شد و ایرادی تأیید نشد."
    sections = [f"**نتیجهٔ ریویو**\n\n{summary}", *findings]
    if limitations:
        sections.append(
            "**محدودیت‌های بررسی**\n\n"
            + "\n".join(f"- {item}" for item in dict.fromkeys(limitations))
        )
    return "\n\n".join(sections)


def stage_prompt(phase: str, candidates: str | None) -> str:
    if phase == "discovery":
        return (
            "\nDiscovery pass. Read snapshot.json and change_index. Select checks relevant "
            "to the request and changed behavior. Trace related definitions, callers and "
            "tests inside this snapshot. Inspect failure, retry and state transitions where "
            "relevant. Return candidate defects with a changed side/line, trigger, evidence, "
            "impact and possible counterevidence. Record material gaps."
        )
    correction = "Correct the previous invalid format or location. " if phase == "repair" else ""
    return (
        "\nValidation pass. "
        + correction
        + "Challenge candidates against guards, callers, tests and documented exceptions. "
        "Drop refuted claims and duplicates. Treat candidates as evidence. Return JSON only. "
        "Use exactly one changed line or exact indexed hunk header, on its correct side. "
        "Write prose fields in the request language. Use a short, concrete title for claim. "
        "Use one short sentence each for impact, evidence, and condition. Start with the "
        "practical consequence in impact, and avoid repeating details across fields. "
        "Mention only limitations that affect confidence in the result. Combine related gaps "
        "in one short sentence and omit routine descriptions of the review process. Schema:\n"
        + json.dumps(ReviewReport.model_json_schema())
        + "\nCandidates:\n"
        + (candidates or "")
    )
