"""Local JSONL usage. Never print conversation content or send it to a relay."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys

from ttyx_ui import Console

FIELDS = ("input", "cached", "written", "output")


def counts(usage, tool):
    if tool == "pi":
        keys = ("input", "cacheRead", "cacheWrite", "output")
    elif tool == "codex":
        keys = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")
    else:
        keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
    values = [max(0, int(usage.get(key) or 0)) for key in keys]
    if tool == "codex":
        # Codex includes cache in input, and reasoning in output.
        values[0] = max(0, values[0] - values[1] - values[2])
    return Counter(dict(zip(FIELDS, values)))


def events(file, tool, seen):
    previous = None
    with file.open("rb") as stream:
        for line in stream:
            if (b'token_count' if tool == "codex" else b'"usage"') not in line:
                continue
            try:
                record = json.loads(line)
                day = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).astimezone().date()
                if tool == "codex":
                    payload = record["payload"]
                    if payload.get("type") != "token_count":
                        continue
                    info = payload.get("info") or {}
                    total = info.get("total_token_usage")
                    if total and total == previous:
                        continue
                    usage = info.get("last_token_usage")
                    if usage:
                        value = counts(usage, tool)
                    elif total:
                        value = counts(total, tool) - counts(previous or {}, tool)
                    else:
                        continue
                    previous = total
                else:
                    message = record["message"]
                    if message.get("role") != "assistant":
                        continue
                    value = counts(message["usage"], tool)
                    uid = message.get("id") or record.get("id")
                    if uid:
                        key = (tool, record.get("requestId"), uid)
                        if key in seen:
                            continue
                        seen.add(key)
                if sum(value.values()):
                    yield day, value
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                # An in-progress write or an unrelated event is not a usage sample.
                continue


def report(days):
    home = Path.home()
    codex = Path(os.getenv("CODEX_HOME", home / ".codex"))
    sources = [
        ("codex", codex / "sessions"),
        ("codex", codex / "archived_sessions"),
        ("claude", Path(os.getenv("CLAUDE_CONFIG_DIR", home / ".claude")) / "projects"),
        ("pi", Path(os.getenv("PI_CODING_AGENT_DIR", home / ".pi/agent")) / "sessions"),
    ]
    today = datetime.now().date()
    begin = today - timedelta(days=days - 1)
    by_tool = defaultdict(Counter)
    breakdown = {str(begin + timedelta(days=i)): Counter(dict.fromkeys(FIELDS, 0)) for i in range(days)}
    seen = set()
    skipped = 0
    for tool, root in sources:
        for file in root.rglob("*.jsonl"):
            try:
                if datetime.fromtimestamp(file.stat().st_mtime).date() < begin:
                    continue
                for day, value in events(file, tool, seen):
                    if begin <= day <= today:
                        by_tool[tool].update(value)
                        breakdown[str(day)].update(value)
            except OSError:
                skipped += 1
    # Preserve the original sparse day-to-total JSON mapping for existing consumers.
    daily = {day: sum(row.values()) for day, row in breakdown.items() if any(row.values())}
    return {"from": str(begin), "through": str(today), "tools": dict(by_tool),
            "daily": daily, "daily_breakdown": breakdown, "total": sum(daily.values()), "unreadable": skipped}


AGENTS = {"codex": "Codex", "claude": "Claude Code", "pi": "Pi"}
COLUMNS = ("input", "output", "cached", "written")
TONES = (None, "mint", "violet", "blue", "pink", None)


def short_number(value, tight=False):
    for suffix, scale in (("T", 10**12), ("B", 10**9), ("M", 10**6), ("K", 1000)):
        if value >= scale:
            scaled = value / scale
            if tight and scaled >= 10:
                return f"{scaled:.0f}{suffix}"
            return f"{scaled:.1f}".removesuffix(".0") + suffix
    return str(value)


def table_layout(width, rows):
    """Share one layout so the agent and date columns line up."""
    full = ("Input", "Output", "Cache read", "Cache write", "Total")
    small = ("In", "Out", "Cache R", "Cache W", "Total")
    narrow = ("In", "Out", "Read", "Write", "Total")
    layouts = [
        (full, 2, "{:,}".format),
        (full, 1, "{:,}".format),
        (small, 1, str),
        (small, 1, short_number),
        (narrow, 1, short_number),
        (narrow, 1, lambda n: short_number(n, tight=True)),
    ]
    for headers, gap, number in layouts:
        widths = [5, *map(len, headers)]
        formatted = []
        for label, values in rows:
            if headers != full:
                if label == "Claude Code":
                    label = "Claude"
                elif label[:1].isdigit():
                    label = label[5:]
            cells = (label, *(number(values[k]) for k in COLUMNS), number(sum(values.values())))
            widths = [max(size, len(value)) for size, value in zip(widths, cells)]
            formatted.append(cells)
        extra = width - sum(widths) - gap * len(headers)
        if extra >= 0:
            break
    for i in range(max(0, extra)):
        widths[i % len(widths)] += 1
    return formatted, (headers, widths, " " * gap)


def usage_table(ui, heading, rows, layout, peak_index=None):
    headers, widths, gap = layout
    p = ui.paint
    tones = {"Codex": "mint", "Claude": "violet", "Claude Code": "violet", "Pi": "pink"}
    for index, row in enumerate([(heading, *headers), *rows]):
        summary = row[0] == "Total"
        if summary:
            print("  " + p("─" * (sum(widths) + len(gap) * len(headers)), "muted"))
        line = []
        for i, (value, size) in enumerate(zip(row, widths)):
            text = value.rjust(size) if i else value.ljust(size)
            tone = TONES[i] if index == 0 or summary else None
            if i == 0 and index and not summary:
                tone = tones.get(row[0], "blue")
            if index == peak_index and i == 5:
                tone = "pink"
            line.append(p(text, tone, bold=summary or i in (0, 5)))
        print("  " + gap.join(line))
        if index == 0:
            print("  " + gap.join(p("─" * w, tone or "muted") for w, tone in zip(widths, TONES)))


def line_pixels(points, width, height):
    """Draw each segment on a 2×4 dot grid per terminal cell."""
    bits = ((1, 2, 4, 64), (8, 16, 32, 128))
    canvas = [[0] * width for _ in range(height)]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        steps = max(x1 - x0, abs(y1 - y0), 1)
        for i in range(steps + 1):
            x = x0 + round(i * (x1 - x0) / steps)
            y = y0 + round(i * (y1 - y0) / steps)
            canvas[y // 4][x // 2] |= bits[x % 2][y % 4]
            if x1 - x0 >= abs(y1 - y0):
                canvas[(y + 1) // 4][x // 2] |= bits[x % 2][(y + 1) % 4]
            else:
                canvas[y // 4][(x + 1) // 2] |= bits[(x + 1) % 2][y % 4]
    return canvas


def daily_trend(ui, dates, values, high):
    peak = values[high]
    title = "Token trend"
    peak_date = dates[high] if len(dates) >= 365 else dates[high][5:]
    detail = f"Peak {peak:,} · {peak_date}"
    if len(title) + len(detail) + 6 > ui.width:
        detail = f"Peak {short_number(peak)} · {peak_date}"
    p = ui.paint
    print()
    print("  " + p(title, bold=True) + " " * max(1, ui.width-4-len(title)-len(detail)) + p(detail, "pink"))

    # A zero baseline and evenly spaced local dates, including quiet days.
    target = max(1, (peak + 4) // 5)
    unit = 10 ** (len(str(target)) - 1)
    step = next(n * unit for n in (1, 2, 3, 4, 5, 6, 8, 10) if n * unit >= target)
    ticks = max(2, (peak + step - 1) // step)
    height = ticks * 2 + 1
    labels = {2 * i: short_number((ticks - i) * step) for i in range(ticks + 1)}
    margin = max(map(len, labels.values()))
    width = max(8, ui.width - 4 - margin - 2)
    end = len(dates) - 1
    points = []
    markers = set()
    for i, value in enumerate(values):
        x = 2 + i * (width - 5) / end
        y = (ticks * step - value) * (height - 1) / (ticks * step)
        dot_y = 1 + round(4 * y)
        if len(dates) <= width // 3 or i == high:
            # Keep the stroke within the marker cell, retaining sub-cell slopes.
            x = round(x)
            row = round(y)
            markers.add((x, row))
            dot_y = min(4 * row + 2, max(4 * row, dot_y))
        points.append((round(2 * x), dot_y))
    canvas = line_pixels(points, width, height)
    top = (points[high][0] // 2, points[high][1] // 4)
    for y, row in enumerate(canvas):
        axis = labels.get(y, "").rjust(margin) + (" ┤" if y in labels else " │")
        line = [p(axis, "muted")]
        for x, dots in enumerate(row):
            if (x, y) == top:
                line.append(p("●", "pink", bold=True))
            elif (x, y) in markers:
                line.append(p("●", "mint"))
            elif dots:
                line.append(p(chr(0x2800 + dots), "mint"))
            elif y in labels and x % 4 == 2:
                line.append(p("·", "muted"))
            else:
                line.append(" ")
        print("  " + "".join(line).rstrip())

    # Thin out date labels only. Keep both endpoints and all data points.
    dated = [d[2:] if len(dates) >= 365 else d[5:] for d in dates]
    size = len(dated[0])
    count = min(len(dates), max(2, (width + 1) // (size + 1)))
    while True:
        indices = [round(j * end / (count - 1)) for j in range(count)]
        starts = [max(0, min(width - size, points[i][0] // 2 - size // 2)) for i in indices]
        if count == 2 or all(b - a > size for a, b in zip(starts, starts[1:])):
            break
        count -= 1
    legend = [" "] * width
    for x, i in zip(starts, indices):
        legend[x:x + size] = dated[i]
    print(" " * (4 + margin) + p("".join(legend), "muted"))


def display(data):
    ui = Console()
    period = ("Today  ·  " + data["through"] if data["from"] == data["through"]
              else data["from"] + "  –  " + data["through"])
    ui.header("Token usage", period)
    if data["tools"]:
        agents = [(AGENTS[key], counts) for key, counts in data["tools"].items()]
        agents.sort(key=lambda item: sum(item[1].values()), reverse=True)
        total = ("Total", sum(data["tools"].values(), Counter()))
        if len(agents) > 1:
            agents.append(total)
        days = list(data["daily_breakdown"].items()) if data["from"] != data["through"] else []
        rows, layout = table_layout(ui.width - 4, agents + days + ([total] if days else []))
        usage_table(ui, "Agent", rows[:len(agents)], layout)
        if days:
            print()
            print("  " + ui.paint("Daily totals", bold=True))
            dates = [day for day, _ in days]
            values = [sum(row.values()) for _, row in days]
            high = values.index(max(values))
            usage_table(ui, "Date", rows[len(agents):], layout, peak_index=high + 1)
            daily_trend(ui, dates, values, high)
    else:
        print("  No token usage recorded for this period.")
        print(ui.paint("  Checked local Codex, Claude Code and Pi logs.", "muted"))
    print()
    if data["unreadable"]:
        print("Unreadable files:", data["unreadable"], file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="ttyx token", description="Show local token usage by agent. Multi-day reports include daily counts and a trend chart.")
    parser.add_argument("--days", type=int, default=1, help="Local calendar days including today (default 1)")
    parser.add_argument("--json", action="store_true", help="Export exact counts as JSON")
    args = parser.parse_args()
    if not 1 <= args.days <= 3650:
        parser.error("--days must be between 1 and 3650")
    data = report(args.days)
    if args.json:
        print(json.dumps(data))
    else:
        display(data)
