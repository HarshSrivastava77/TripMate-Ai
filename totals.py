"""Check the totals in a generated plan.

Language models are unreliable at adding up. This recalculates the rupee total of
every Markdown table and corrects it when it does not match the rows above.
"""

import re

SPACES = "\u00a0\u2007\u2009\u202f"
# Ranges (₹100-200), rates (₹2,000 per night) and short forms (₹2k) do not match,
# because adding them up would give a wrong total.
AMOUNT = re.compile(
    r"₹\s*(\d{1,3}(?:[, ]\d{2,3})+|\d+)"
    r"(?![\d.]|[, ]\d|\s*(?:k|lakh|lac|crore|cr|per|each|x)\b"
    r"|\s*[/×]|\s*(?:[-–—]|to\b)\s*₹?\d)",
    re.I,
)
PLAIN_NUMBER = re.compile(r"[*_\s]*(\d{1,3}(?:[, ]\d{2,3})+|\d+)[*_\s]*")
TOTAL_LABEL = re.compile(r"[\W_]*(?:grand |estimated |overall )*total\b", re.I)
CORRECTION_NOTE = "*The total above was recalculated from the table rows.*"


def clean_text(text: str) -> str:
    """Replace special spaces and hyphens that stop long lines from wrapping."""
    text = re.sub(f"[{SPACES}]", " ", text)
    return text.replace("\u2011", "-")


def indian_format(number: int) -> str:
    """Format a number with Indian digit grouping, such as 1,70,000."""
    digits = str(number)
    head, tail = digits[:-3], digits[-3:]
    head = re.sub(r"(?<=\d)(?=(\d{2})+$)", ",", head)
    return f"{head},{tail}" if head else tail


def _tidy_amounts(text: str) -> str:
    """Write every rupee amount the same way: ₹2 19 000 and ₹219,000 as ₹2,19,000."""
    return re.sub(
        r"(₹\s*)(\d{1,3}(?:([, ])\d{2,3})(?:\3\d{2,3})*)(?![\d]|[, ]\d)",
        lambda match: match[1] + indian_format(int(re.sub(r"\D", "", match[2]))),
        text,
    )


def _cells(line: str) -> list[str]:
    return line.strip().strip("|").split("|")


def _amounts(cell: str, rupee_column: bool) -> list[re.Match] | None:
    """Return the rupee amounts in a cell, or None if it cannot be read safely."""
    matches = list(AMOUNT.finditer(cell))
    if matches:
        return matches if len(matches) == cell.count("₹") else None
    if rupee_column and (match := PLAIN_NUMBER.fullmatch(cell)):
        return [match]
    return None if re.search(r"\d", cell) else []


def _value(match: re.Match) -> int:
    return int(re.sub(r"\D", "", match.group(1)))


def _corrected_cell(column: list[str], total: str, rupee_column: bool) -> str:
    """Return the total cell with the right sums, or unchanged when unsure."""
    totals = _amounts(total, rupee_column)
    rows = [_amounts(cell, rupee_column) for cell in column]
    if not totals or any(row is None for row in rows):
        return total

    filled = [row for row in rows if row]
    if len(filled) < 2 or any(len(row) != len(totals) for row in filled):
        return total

    sums = [sum(_value(row[i]) for row in filled) for i in range(len(totals))]
    for match, correct in zip(totals, sums):
        # A total for the whole group can be a multiple of per-person rows.
        if correct and any(
            abs(_value(match) - correct * people) <= correct * people * 0.01
            for people in range(2, 11)
        ):
            return total

    for match, correct in reversed(list(zip(totals, sums))):
        if _value(match) != correct:
            total = total[: match.start(1)] + indian_format(correct) + total[match.end(1) :]
    return total


def _corrected_table(lines: list[str]) -> list[str]:
    header, rows = _cells(lines[0]), [_cells(line) for line in lines[2:]]
    index = next(
        (i for i, row in enumerate(rows) if TOTAL_LABEL.match(row[0])), None
    )
    if index is None or any(len(row) != len(header) for row in rows[: index + 1]):
        return lines
    if any("total" in row[0].lower() for row in rows[:index]):
        return lines  # Subtotals would be counted twice

    corrected = rows[index].copy()
    for column in range(1, len(header)):
        corrected[column] = _corrected_cell(
            [row[column] for row in rows[:index]],
            rows[index][column],
            "₹" in header[column] or "INR" in header[column],
        )
    if corrected == rows[index]:
        return lines

    result = lines.copy()
    result[index + 2] = f"|{'|'.join(corrected)}|"
    return [*result, "", CORRECTION_NOTE]


def fix_totals(markdown: str) -> str:
    """Correct wrong totals in every Markdown table of a plan."""
    output: list[str] = []
    table: list[str] = []

    for line in [*_tidy_amounts(clean_text(markdown)).split("\n"), ""]:
        if line.lstrip().startswith("|"):
            table.append(line)
            continue
        if table:
            output += _corrected_table(table) if len(table) > 3 else table
            table = []
        output.append(line)

    return "\n".join(output[:-1])
