import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .config import Config

H2_RE = re.compile(r"^\s*##\s+(?P<title>.+?)\s*$")
H3_RE = re.compile(r"^\s*###\s+(?P<title>.+?)\s*$")
CHECKBOX_RE = re.compile(r"^\s*(?:[-*]\s+)?\[(?P<mark>[ xX])\]\s+(?P<body>.+?)\s*$")
CARRY_OVER_PREFIX = "Carry-over from "
CATCHUP_START_MARKER = "<!-- todo catchup start -->"
CATCHUP_END_MARKER = "<!-- todo catchup end -->"


@dataclass(frozen=True, slots=True)
class PriorNote:
    note_date: date
    path: Path


@dataclass(frozen=True, slots=True)
class CheckboxEntry:
    section: str
    body: str
    checked: bool
    in_generated_section: bool = False


@dataclass(frozen=True, slots=True)
class CatchupScanResult:
    scanned_files_count: int
    grouped_tasks: dict[str, list[str]]
    scanned_start: date | None
    scanned_end: date | None


def note_path_for_date(config: Config, note_date: date) -> Path:
    filename = f"{note_date.isoformat()}.md"
    if config.layout == "flat":
        return config.notes_dir / filename

    return config.notes_dir / f"{note_date:%Y}" / f"{note_date:%m}" / filename


def render_note_header(note_date: date) -> str:
    return f"# {note_date.isoformat()}\n"


def find_latest_note_before(notes_dir: Path, before: date) -> PriorNote | None:
    notes = list_dated_notes(notes_dir, before=before)
    if not notes:
        return None

    return notes[-1]


def parse_note_date(path: Path) -> date | None:
    try:
        return date.fromisoformat(path.stem)
    except ValueError:
        return None


def list_dated_notes(
    notes_dir: Path, *, before: date, since: date | None = None
) -> list[PriorNote]:
    if not notes_dir.exists():
        return []

    notes: list[PriorNote] = []
    for path in notes_dir.rglob("*.md"):
        parsed = parse_note_date(path)
        if parsed is None or parsed >= before:
            continue
        if since is not None and parsed < since:
            continue
        notes.append(PriorNote(note_date=parsed, path=path))

    return sorted(notes, key=lambda note: (note.note_date, note.path.as_posix()))


def iter_checkbox_entries(markdown: str) -> list[CheckboxEntry]:
    entries: list[CheckboxEntry] = []
    current_section = "General"
    in_carry_over_section = False
    in_catchup_block = False

    for line in markdown.splitlines():
        stripped_line = line.strip()
        if stripped_line == CATCHUP_START_MARKER:
            in_catchup_block = True
            in_carry_over_section = False
            current_section = "General"
            continue

        if stripped_line == CATCHUP_END_MARKER:
            in_catchup_block = False
            in_carry_over_section = False
            current_section = "General"
            continue

        section_match = H2_RE.match(line)
        if section_match:
            heading = section_match.group("title").strip()
            if in_catchup_block and heading == "Catch-up":
                in_carry_over_section = False
                current_section = "General"
                continue

            in_carry_over_section = heading.startswith(CARRY_OVER_PREFIX)
            current_section = "General" if in_carry_over_section else heading
            continue

        if in_carry_over_section or in_catchup_block:
            subsection_match = H3_RE.match(line)
            if subsection_match:
                current_section = subsection_match.group("title").strip()
                continue

        checkbox_match = CHECKBOX_RE.match(line)
        if checkbox_match is None:
            continue

        entries.append(
            CheckboxEntry(
                section=current_section,
                body=checkbox_match.group("body").strip(),
                checked=checkbox_match.group("mark") != " ",
                in_generated_section=in_carry_over_section or in_catchup_block,
            )
        )

    return entries


@dataclass(slots=True)
class _TaskState:
    entry: CheckboxEntry
    checked_during_week: bool = False


class _TaskHistory:
    """Track the latest checkbox state in first-seen order."""

    def __init__(self) -> None:
        self.tasks: list[_TaskState] = []
        self._by_body: dict[str, dict[str, _TaskState]] = {}

    def add_note(self, markdown: str, *, in_review_week: bool = False) -> None:
        for entry in iter_checkbox_entries(markdown):
            sections = self._by_body.setdefault(entry.body, {})
            task = sections.get(entry.section)

            # A handwritten completion in a new section can move a single open
            # task. Generated lists already preserve the original section.
            if (
                task is None
                and entry.checked
                and not entry.in_generated_section
                and len(sections) == 1
            ):
                previous = next(iter(sections.values()))
                if not previous.entry.checked:
                    task = sections.pop(previous.entry.section)

            if task is None:
                task = _TaskState(entry)
                self.tasks.append(task)
            else:
                task.entry = entry
            sections[entry.section] = task
            if in_review_week and entry.checked:
                task.checked_during_week = True

    def unchecked(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {}
        for task in self.tasks:
            if not task.entry.checked:
                grouped.setdefault(task.entry.section, []).append(task.entry.body)
        return grouped


def collect_unchecked_tasks(markdown: str) -> dict[str, list[str]]:
    """Return unchecked checkbox items grouped by note section title."""
    history = _TaskHistory()
    history.add_note(markdown)
    return history.unchecked()


def scan_catchup_tasks_from_notes(notes: list[PriorNote]) -> CatchupScanResult:
    history = _TaskHistory()
    for note in notes:
        history.add_note(note.path.read_text(encoding="utf-8"))

    return CatchupScanResult(
        scanned_files_count=len(notes),
        grouped_tasks=history.unchecked(),
        scanned_start=notes[0].note_date if notes else None,
        scanned_end=notes[-1].note_date if notes else None,
    )


def scan_catchup_tasks(
    notes_dir: Path, *, before: date, since: date | None = None
) -> CatchupScanResult:
    notes = list_dated_notes(notes_dir, before=before, since=since)
    return scan_catchup_tasks_from_notes(notes)


def render_carry_over(
    previous_date: date,
    grouped_tasks: dict[str, list[str]],
    *,
    bullet_marker: str,
) -> str:
    lines = [f"## Carry-over from {previous_date.isoformat()}", ""]
    for section, tasks in grouped_tasks.items():
        lines.append(f"### {section}")
        lines.append("")
        for task in tasks:
            lines.append(f"{bullet_marker} [ ] {task}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_catchup_block(grouped_tasks: dict[str, list[str]], *, bullet_marker: str) -> str:
    lines = [CATCHUP_START_MARKER, "## Catch-up", ""]
    for section, tasks in grouped_tasks.items():
        lines.append(f"### {section}")
        lines.append("")
        for task in tasks:
            lines.append(f"{bullet_marker} [ ] {task}")
        lines.append("")
    lines.append(CATCHUP_END_MARKER)
    return "\n".join(lines).rstrip() + "\n"


def replace_catchup_block(markdown: str, block: str | None) -> str:
    start_idx = markdown.find(CATCHUP_START_MARKER)
    end_idx = markdown.find(CATCHUP_END_MARKER)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        end_idx += len(CATCHUP_END_MARKER)
        prefix = markdown[:start_idx].rstrip()
        suffix = markdown[end_idx:].lstrip("\n")
        parts = [
            part for part in (prefix, block.rstrip() if block else "", suffix.rstrip()) if part
        ]
        if not parts:
            return ""
        return "\n\n".join(parts) + "\n"

    if block is None:
        return markdown if markdown.endswith("\n") or not markdown else f"{markdown}\n"

    base = markdown.rstrip()
    if not base:
        return block

    return f"{base}\n\n{block}"


@dataclass(frozen=True, slots=True)
class WeekRange:
    monday: date
    sunday: date
    cutoff: date


@dataclass(frozen=True, slots=True)
class WeeklyReviewResult:
    week: WeekRange
    done: dict[str, list[str]]
    open: dict[str, list[str]]
    scanned_files_count: int


def iso_week_range(anchor: date) -> WeekRange:
    """Return ISO week boundaries for the week containing *anchor*.

    For the current (partial) week the cutoff is *anchor* itself rather
    than Sunday, so future days are excluded from the report.
    """
    monday = anchor - timedelta(days=anchor.weekday())
    sunday = monday + timedelta(days=6)
    return WeekRange(monday=monday, sunday=sunday, cutoff=min(anchor, sunday))


def iso_week_range_from_week(iso_year: int, iso_week: int) -> WeekRange:
    """Return ISO week boundaries for a specific ISO year/week number."""
    monday = date.fromisocalendar(iso_year, iso_week, 1)
    sunday = monday + timedelta(days=6)
    return WeekRange(monday=monday, sunday=sunday, cutoff=sunday)


def compute_weekly_review(notes_dir: Path, week: WeekRange) -> WeeklyReviewResult:
    """Compute a weekly review from dated notes.

    Scans all notes up to and including *week.cutoff* to determine the
    latest known state of every task.

    Classification:
    * **done** – task was checked at least once during the selected week
      *and* its latest known state by the cutoff is checked.
    * **open** – task's latest known state by the cutoff is unchecked.
    * Tasks completed before the week and unchanged are excluded.
    """
    all_notes = list_dated_notes(notes_dir, before=week.cutoff + timedelta(days=1))

    history = _TaskHistory()
    for note in all_notes:
        history.add_note(
            note.path.read_text(encoding="utf-8"), in_review_week=note.note_date >= week.monday
        )

    done: dict[str, list[str]] = {}
    for task in history.tasks:
        if task.entry.checked and task.checked_during_week:
            done.setdefault(task.entry.section, []).append(task.entry.body)

    return WeeklyReviewResult(
        week=week,
        done=done,
        open=history.unchecked(),
        scanned_files_count=len(all_notes),
    )
