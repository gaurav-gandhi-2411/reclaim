from __future__ import annotations

# ADR-0059: adding or removing ONE element of one string array in a TOML file, leaving every other
# byte (comments, order, line endings) alone. `tomllib` reads only, so the positions are found here.
# Nothing here is trusted on its own: `reclaim.config` parses the result and compares it with what
# was meant before it writes.
import re
import tomllib
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Element:
    start: int
    end: int
    value: object


@dataclass(frozen=True, slots=True)
class Array:
    open: int  # index of `[`
    close: int  # index of `]`
    elements: tuple[Element, ...]


def _skip_space(text: str, at: int, *, also: str = "") -> int:
    """Past blanks, line ends, comments and any character of `also`."""
    while at < len(text):
        if text[at] == "#":
            end = text.find("\n", at)
            at = len(text) if end < 0 else end
        elif text[at] in " \t\r\n" or text[at] in also:
            at += 1
        else:
            break
    return at


def _skip_string(text: str, at: int) -> int:
    quote = text[at]
    closer = quote * 3 if text.startswith(quote * 3, at) else quote
    i = at + len(closer)
    while i < len(text):
        if quote == '"' and text[i] == "\\":
            i += 2
        elif text.startswith(closer, i):
            i += len(closer)
            # `"""a""""` ends with a quote that belongs to the string
            while len(closer) == 3 and i < len(text) and text[i] == quote:
                i += 1
            return i
        else:
            i += 1
    return len(text)


def _skip_value(text: str, at: int) -> int:
    if at >= len(text):
        return at
    if text[at] in "\"'":
        return _skip_string(text, at)
    if text[at] not in "[{":
        match = re.compile(r"[^,\]\}#\r\n]*").match(text, at)
        assert match is not None  # noqa: S101 -- the pattern matches the empty string
        return at + len(match.group().rstrip())
    depth = 0
    while at < len(text):
        char = text[at]
        if char in "\"'":
            at = _skip_string(text, at)
            continue
        if char == "#":
            at = _skip_space(text, at)
            continue
        depth += 1 if char in "[{" else -1 if char in "]}" else 0
        at += 1
        if depth == 0:
            break
    return at


def _names(key: str) -> tuple[str, ...]:
    return tuple(part.strip().strip("\"'") for part in key.split("."))


def _statements(text: str) -> list[tuple[str, tuple[str, ...], int]]:
    """`("table", name, end of its line)` and `("key", full name, start of its value)`."""
    out: list[tuple[str, tuple[str, ...], int]] = []
    table: tuple[str, ...] = ()
    at = _skip_space(text, 0)
    while at < len(text):
        if text[at] == "[":
            end = text.find("\n", at)
            end = len(text) if end < 0 else end + 1
            header = text[at:end].split("#", 1)[0].strip()
            # `[[x]]` is a list of tables, not the table `x`
            table = ("[[",) if header.startswith("[[") else _names(header.strip("[]"))
            out.append(("table", table, end))
            at = _skip_space(text, end)
            continue
        equals = text.find("=", at)
        if equals < 0:
            break
        value = _skip_space(text, equals + 1)
        out.append(("key", (*table, *_names(text[at:equals])), value))
        at = _skip_space(text, _skip_value(text, value))
    return out


def find_array(text: str, table: str, key: str) -> Array | None:
    """The array `table.key` of a file `tomllib` accepts; None when it is not written as one."""
    for kind, name, at in _statements(text):
        if kind != "key" or name != (table, key) or not text.startswith("[", at):
            continue
        elements: list[Element] = []
        i = _skip_space(text, at + 1, also=",")
        while i < len(text) and text[i] != "]":
            end = _skip_value(text, i)
            if end <= i:
                return None
            elements.append(Element(i, end, tomllib.loads(f"v={text[i:end]}")["v"]))
            i = _skip_space(text, end, also=",")
        return Array(at, i, tuple(elements))
    return None


def _literal(value: str) -> str:
    """A TOML basic string. Callers refuse control characters before they get here."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def append_string(text: str, table: str, key: str, value: str) -> str:
    """`text` with `value` at the end of the array `table.key`, which is made when missing."""
    newline = "\r\n" if "\r\n" in text else "\n"
    item = _literal(value)
    array = find_array(text, table, key)
    if array is None:
        line = f"{key} = [{item}]{newline}"
        for kind, name, at in _statements(text):
            if kind == "table" and name == (table,):
                head = text[:at] if text[:at].endswith("\n") else text[:at] + newline
                return head + line + text[at:]
        head = text if not text or text.endswith("\n") else text + newline
        return f"{head}{newline if head else ''}[{table}]{newline}{line}"
    if not array.elements:
        return text[: array.open + 1] + item + text[array.open + 1 :]
    last = array.elements[-1]
    comma = _skip_space(text, last.end)
    has_comma = text[comma : comma + 1] == ","
    after = comma + 1 if has_comma else last.end
    line_end = text.find("\n", after)
    if line_end < 0 or line_end > array.close:  # the `]` is on the same line
        return f"{text[: last.end]}, {item}{text[last.end :]}"
    if text[line_end - 1] == "\r":
        line_end -= 1
    line_start = text.rfind("\n", 0, last.start) + 1
    indent = re.compile(r"[ \t]*").match(text, line_start)
    assert indent is not None  # noqa: S101 -- the pattern matches the empty string
    added = f"{newline}{indent.group() or '    '}{item}{',' if has_comma else ''}"
    head = text[:line_end]
    if not has_comma:
        head = f"{text[: last.end]},{text[last.end : line_end]}"
    return head + added + text[line_end:]


def remove_string(text: str, table: str, key: str, value: str) -> str:
    """`text` without every element of `table.key` that equals `value`. A comment stays."""
    while True:
        array = find_array(text, table, key)
        if array is None:
            return text
        index = next((i for i, e in enumerate(array.elements) if e.value == value), None)
        if index is None:
            return text
        text = _without(text, array, index)


def _without(text: str, array: Array, index: int) -> str:
    element = array.elements[index]
    start, end = element.start, element.end
    comma = _skip_space(text, end)
    if text[comma : comma + 1] == ",":
        # only the element and its comma; anything written between them stays
        rest = text[end:comma] + text[comma + 1 :]
    else:
        rest = text[end:]
        before = array.elements[index - 1].end if index else None
        if before is not None and re.fullmatch(r"[ \t]*,[ \t]*", text[before:start]):
            return text[:before] + rest  # `"a", "b"]`: the separator goes with the last one
    head = text[:start]
    line_start = head.rfind("\n") + 1
    if not head[line_start:].strip():
        line_end = rest.find("\n")
        tail = rest if line_end < 0 else rest[:line_end]
        if line_end >= 0 and not tail.strip():
            return head[:line_start] + rest[line_end + 1 :]  # a line of its own goes
        return head + rest.lstrip(" \t")
    return head + rest.lstrip(" \t")
