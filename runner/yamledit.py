"""Edit a workflow file in place, keeping every byte that is not edited (comments, layout, texts).

    splice(text, changes)                    dotted path -> new value, each written in its span
    replace_block(text, dotted, yaml_text)   one block (a flow, a summary, ...) replaced by new YAML
    block_text(text, dotted)                 the YAML text of that block, for "Edit as YAML"
    literal(text, indent)                    a text as a YAML literal block, or None

Every edit is checked by reading the result again: each edited value must read back exactly, and
every other value must be unchanged. If not, EditError (a guard against a bug here): the caller
writes nothing. A dotted path names keys of mappings (a key may hold dots:
runner.codex_settings.agents.enabled) and items of lists by position (from 0) or by their `id`
(steps.evaluation.do.judge.attempts).

Python 3.8 with the standard library and PyYAML only: the web UI loads this file by path.
"""

import copy
import json
import math
import re

import yaml


class EditError(Exception):
    """An edit that cannot be made exactly; nothing should be written."""


class Delete:
    """The value of a change that removes a key (from a block mapping)."""

    def __repr__(self):
        return "DELETE"


DELETE = Delete()
# Characters a YAML text cannot hold as written, or reads as line breaks: they are written escaped.
ESCAPED = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ufeff\ufffe\uffff"
                     "\ud800-\udfff]")


# ==================================================================================================
# Reading
# ==================================================================================================
def compose(text):
    """(root node, data) of a YAML text, or EditError when it is not YAML."""
    loader = yaml.SafeLoader(text)
    try:
        root = loader.get_single_node()
        data = loader.construct_document(root) if root is not None else None
    except yaml.YAMLError as error:
        raise EditError(f"the text is not YAML: {error}") from None
    finally:
        loader.dispose()
    return root, data


def key_text(node):
    return node.value if isinstance(node, yaml.ScalarNode) else None


class Place:
    """Where a dotted path leads in the node tree: the value node, its key node (None for an item
    of a list), the way there in the parsed data ([("key", text) or ("index", n), ...]), and
    whether it lies inside a flow collection ([...] or {...})."""

    def __init__(self, node, key, steps, in_flow):
        self.node, self.key, self.steps, self.in_flow = node, key, steps, in_flow


def locate(root, dotted):
    """(Place, rest): the Place of the deepest value of a dotted path that is in the text, and the
    rest of the path ("" when the whole path is there)."""
    parts = dotted.split(".") if dotted else []
    node, key, steps, in_flow, index = root, None, [], False, 0
    while index < len(parts):
        inside_flow = in_flow or getattr(node, "flow_style", False) is True
        if isinstance(node, yaml.MappingNode):
            found = None
            for end in range(len(parts), index, -1):  # the longest key that fits
                wanted = ".".join(parts[index:end])
                for key_node, value_node in node.value:  # the later of two equal keys wins
                    if key_text(key_node) == wanted:
                        found = (key_node, value_node, end, wanted)
                if found:
                    break
            if not found:
                break
            key, node, index = found[0], found[1], found[2]
            steps.append(("key", found[3]))
        elif isinstance(node, yaml.SequenceNode):
            part, position = parts[index], None
            if part.isdigit() and int(part) < len(node.value):
                position = int(part)
            else:
                for number, item in enumerate(node.value):
                    if isinstance(item, yaml.MappingNode) and any(
                        key_text(k) == "id" and isinstance(v, yaml.ScalarNode) and v.value == part
                        for k, v in item.value
                    ):
                        position = number
            if position is None:
                break
            key, node, index = None, node.value[position], index + 1
            steps.append(("index", position))
        else:
            break
        in_flow = inside_flow
    return Place(node, key, steps, in_flow), ".".join(parts[index:])


def data_at(data, steps):
    """(container, key) of the parsed data that holds the value a Place's steps lead to."""
    container = data
    for kind, part in steps[:-1]:
        container = container[part] if kind == "index" else container[data_key(container, part)]
    kind, part = steps[-1]
    return container, (part if kind == "index" else data_key(container, part))


def data_key(mapping, text):
    """The key of a parsed mapping that a key written as `text` became."""
    if text in mapping:
        return text
    for key in mapping:
        if str(key) == text:
            return key
    raise EditError(f"no key {text}")


# ==================================================================================================
# Spans: the characters a value takes in the text
# ==================================================================================================
def content_end(text, node):
    """Where a value's own characters end (the index after them): for a block scalar, its last
    line without the line breaks and blank lines after it; for a block collection, the end of its
    last value."""
    if isinstance(node, yaml.ScalarNode):
        end = node.end_mark.index
        if node.style in ("|", ">"):
            lines = text[node.start_mark.index:end].rstrip("\r\n").split("\n")
            while len(lines) > 1 and not lines[-1].strip():
                lines.pop()
            end = node.start_mark.index + len("\n".join(lines))
        return end
    if node.flow_style or not node.value:
        return node.end_mark.index
    if isinstance(node, yaml.MappingNode):
        return max(max(content_end(text, key), content_end(text, value))
                   for key, value in node.value)
    return max(content_end(text, item) for item in node.value)


def line_start(text, index):
    return text.rfind("\n", 0, index) + 1


def line_end(text, index):
    """Where the line that holds `index` ends: at its line break (CR LF or LF), or the end."""
    found = text.find("\n", index)
    if found < 0:
        return len(text)
    return found - 1 if found > 0 and text[found - 1] == "\r" else found


def next_line(text, index):
    """Where the line after the one that holds `index` begins (the text's end when none does)."""
    found = text.find("\n", index)
    return len(text) if found < 0 else found + 1


def newline_of(text):
    return "\r\n" if "\r\n" in text else "\n"


# ==================================================================================================
# Writing values
# ==================================================================================================
def number_text(value):
    """A number as YAML 1.1 reads it back (PyYAML needs a dot in a float: 1.0e+20)."""
    if isinstance(value, int):
        return str(value)
    if math.isnan(value):
        return ".nan"
    if math.isinf(value):
        return ".inf" if value > 0 else "-.inf"
    text = repr(value)
    if "e" in text and "." not in text.split("e")[0]:
        mantissa, exponent = text.split("e")
        text = f"{mantissa}.0e{exponent}"
    return text


def quoted(text):
    """A text as a YAML double-quoted scalar: JSON's quoting, plus escapes for the characters YAML
    reads as line breaks or cannot hold (NEL, U+2028, U+2029, controls, a byte-order mark)."""
    inside = json.dumps(text, ensure_ascii=False)
    return ESCAPED.sub(lambda found: "\\u%04x" % ord(found.group()), inside)


def reads_back(document, expected):
    """True when a small YAML document reads back as `expected`, exactly."""
    try:
        return same(yaml.safe_load(document), expected)
    except yaml.YAMLError:
        return False


def plain(text, in_flow):
    """A text as a plain scalar when that reads back exactly, on one line; else None."""
    if not text or text != text.strip() or ESCAPED.search(text) or re.search(r"[\n\r\t]", text):
        return None
    if in_flow and re.search(r"[,\[\]{}]", text):
        return None
    document, expected = (f"[{text}]", [text]) if in_flow else (f"k: {text}", {"k": text})
    return text if reads_back(document, expected) else None


def single_quoted(text):
    """A text in single quotes, or None when it does not fit on one line."""
    if re.search(r"[\n\r]", text) or ESCAPED.search(text):
        return None
    return "'" + text.replace("'", "''") + "'"


def literal(text, indent):
    """`text` as a YAML literal block for a key at column `indent` (its lines two spaces deeper):
    "|" keeps one final line break, "|-" none, "|+" more; "|2" when the first line that is not
    empty starts with a space. None when a literal block would not show the text plainly and
    exactly (a CR, NEL, U+2028, a control character, a tab, spaces at the end of a line, an empty
    text) or does not read back exactly: such a text is written JSON-quoted, where every
    character is visible."""
    if not isinstance(text, str) or not text or ESCAPED.search(text) or re.search(r"[\r\t]", text) \
            or re.search(r" \n| $", text):
        return None
    if text.endswith("\n\n") or text == "\n":
        chomp, body = "+", text[:-1]
    elif text.endswith("\n"):
        chomp, body = "", text[:-1]
    else:
        chomp, body = "-", text
    lines = body.split("\n")
    first = next((line for line in lines if line.strip()), "")
    indicator = "2" if first.startswith(" ") or not first else ""
    pad = " " * (indent + 2)
    block = "|" + indicator + chomp + "\n" + "\n".join(pad + line if line else "" for line in lines)
    document = " " * indent + "k: " + block + "\n" + " " * indent + "z: 1\n"
    return block if reads_back(document, {"k": text, "z": 1}) else None


def written(value, old, column, in_flow, block=False, safe=False):
    """The YAML text of a new value at the place of the node `old` (None for a new key at
    `column`): in the old one's style when that reads back exactly, else JSON-quoted. `block`:
    a literal block may start there (the value of a key of a block mapping). `safe`: every text
    JSON-quoted (always exact on one line)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return number_text(value)
    if isinstance(value, str):
        if safe:
            return quoted(value)
        style = old.style if isinstance(old, yaml.ScalarNode) else None
        if block and (style in ("|", ">") or ("\n" in value and style not in ("'", '"'))):
            found = literal(value, column)
            if found is not None:
                return found
        if style == "'":
            return single_quoted(value) or quoted(value)
        if style == '"':
            return quoted(value)
        return plain(value, in_flow) or quoted(value)
    if isinstance(value, list):
        return "[" + ", ".join(written(item, None, column, True, safe=safe) for item in value) + "]"
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            if not isinstance(key, str):
                raise EditError(f"a key must be a text: {key!r}")
            name = quoted(key) if safe else (plain(key, True) or quoted(key))
            parts.append(f"{name}: {written(item, None, column, True, safe=safe)}")
        return "{" + ", ".join(parts) + "}"
    raise EditError(f"cannot write a value of type {type(value).__name__}")


# ==================================================================================================
# Edits
# ==================================================================================================
def splice(text, changes):
    """The text with each dotted path set to its new value. Only the characters of each edited
    value change: its key, its comments and every other byte stay; a change to the value already
    there changes nothing. A value keeps its style when that reads back exactly (a plain word stays
    plain, a |/|- block stays a block), else it is JSON-quoted. A path whose last part is not there
    is added to the mapping that holds it (at the end of a block mapping, on a line of its own);
    DELETE removes a key of a block mapping. Changes are made in their order: one inside a value
    an earlier change replaced applies to the new value. EditError when a change cannot be made
    exactly (nothing should then be written)."""
    root, data = compose(text)
    if root is None:
        raise EditError("the text is empty")
    try:  # every change at once, in its preferred style: one more reading checks them all
        return apply(text, root, data, list(changes.items()), safe=False)
    except EditError:
        pass
    for dotted, value in changes.items():  # else one at a time (a later change wins over
        # an earlier one it lies in), JSON-quoted when the preferred style does not read back
        root, data = compose(text)
        try:
            text = apply(text, root, data, [(dotted, value)], safe=False)
        except EditError:
            text = apply(text, root, data, [(dotted, value)], safe=True)
    return text


def apply(text, root, data, changes, safe):
    """The text with `changes` made (see splice), checked by reading it again."""
    edits, expected = [], copy.deepcopy(data)
    newline = newline_of(text)
    for order, (dotted, value) in enumerate(changes):
        place, rest = locate(root, dotted)
        if not rest:
            if not place.steps:
                raise EditError("the whole file cannot be one change: name a value")
            container, key = data_at(expected, place.steps)
            if value is DELETE:
                del container[key]
            elif same(container[key], value):
                continue  # the value is already there: not a byte changes
            else:
                container[key] = copy.deepcopy(value)
            edits.append(change_span(text, place, value, newline, safe) + (order,))
        else:
            if value is DELETE:
                raise EditError(f"{dotted} is not in the file: nothing to delete")
            edits.append(insertion(text, place, rest, value, newline, dotted, safe) + (order,))
            if place.steps:
                container, key = data_at(expected, place.steps)
                container[key][rest] = copy.deepcopy(value)
            else:
                expected[rest] = copy.deepcopy(value)
    if not edits:
        return text
    edits.sort(key=lambda edit: (edit[0], edit[3]))
    for (start, end, _, _), (next_start, _, _, _) in zip(edits, edits[1:]):
        if next_start < end:
            raise EditError("two changes overlap (a value and a value inside it)")
    for start, end, replacement, _ in reversed(edits):
        text = text[:start] + replacement + text[end:]
    _, after = compose(text)
    if not same(after, expected):
        raise EditError("the edited text does not read back as intended: "
                        + first_difference(expected, after))
    return text


def change_span(text, place, value, newline, safe=False):
    """(start, end, replacement) that sets the value at a Place."""
    node = place.node
    if value is DELETE:
        if place.key is None or place.in_flow:
            raise EditError("only a key of a block mapping can be deleted; edit the YAML itself")
        start = line_start(text, place.key.start_mark.index)
        return start, next_line(text, content_end(text, node)), ""
    column = place.key.start_mark.column if place.key is not None else node.start_mark.column
    block = place.key is not None and not place.in_flow
    replacement = written(value, node, column, place.in_flow, block, safe).replace("\n", newline)
    start, end = node.start_mark.index, content_end(text, node)
    if isinstance(node, yaml.ScalarNode) and node.style is None and node.value == "" \
            and place.key is not None:
        # An empty value (`key:` with nothing after it): write it after the colon and a space.
        start = end = text.index(":", place.key.end_mark.index) + 1
        replacement = " " + replacement
    elif block and node.start_mark.line > place.key.start_mark.line \
            and node.start_mark.column <= place.key.start_mark.column:
        # A block list at its key's own indentation (`key:`, then `- item` lines): a value written
        # where the list starts would sit at that indentation, where YAML reads a new key. Write
        # it on one line, indented under the key; the key's line and its comment stay.
        if "\n" in replacement:
            replacement = written(value, node, column, place.in_flow, False, True)
        replacement = " " * (place.key.start_mark.column + 2 - node.start_mark.column) + replacement
    return start, end, replacement


def insertion(text, place, key, value, newline, dotted, safe=False):
    """(start, end, replacement) that adds `key: value` to the mapping at a Place."""
    mapping = place.node
    if not isinstance(mapping, yaml.MappingNode):
        raise EditError(f"{dotted}: no value there, and what would hold it is not a mapping")
    name = plain(key, True) or quoted(key)
    if mapping.flow_style or place.in_flow:
        close = mapping.end_mark.index - 1
        if text[close] != "}":
            raise EditError(f"{dotted}: the end of the mapping {{...}} is not where it should be")
        separator = ", " if mapping.value else ""
        return close, close, f"{separator}{name}: {written(value, None, 0, True, safe=safe)}"
    if not mapping.value:
        raise EditError(f"{dotted}: the mapping that would hold it is empty; edit the YAML itself")
    column = mapping.value[0][0].start_mark.column
    end = line_end(text, content_end(text, mapping))
    item = written(value, None, column, False, True, safe)
    return end, end, ("\n" + " " * column + f"{name}: {item}").replace("\n", newline)


def block_region(text, dotted):
    """(start, end, column, place) of the lines a value takes: from the line after its key when
    the value begins on a later line (comment lines under the key included), else from the value
    itself; to the end of its last line. `column` is the value's indentation."""
    root, _ = compose(text)
    place, rest = locate(root, dotted)
    if rest or not place.steps:
        raise EditError(f"{dotted} is not in the file")
    node = place.node
    start = node.start_mark.index
    if place.key is not None and node.start_mark.line > place.key.start_mark.line:
        start = next_line(text, place.key.end_mark.index)
    end = line_end(text, content_end(text, node))
    return start, end, node.start_mark.column, place


def block_text(text, dotted):
    """The YAML text of the value at a dotted path (a flow, a node, a step's summary), its lines
    moved left by the value's indentation, comments included; replace_block puts an edited copy
    back in its place."""
    start, end, column, place = block_region(text, dotted)
    if place.key is not None and place.node.start_mark.line == place.key.start_mark.line:
        return text[start:end]
    lines = text[start:end].replace("\r\n", "\n").split("\n")
    return "\n".join(line[column:] if line[:column].strip() == "" else line.lstrip()
                     for line in lines)


def replace_block(text, dotted, yaml_text):
    """The text with the value at a dotted path replaced by `yaml_text` (as block_text gave it,
    edited), indented to the place of the old value. Every other byte stays; EditError when the
    result does not read back as the old file with that one value replaced."""
    try:
        new_value = yaml.safe_load(yaml_text)
    except yaml.YAMLError as error:
        raise EditError(f"the new text is not YAML: {error}") from None
    _, data = compose(text)
    start, end, column, place = block_region(text, dotted)
    expected = copy.deepcopy(data)
    container, key = data_at(expected, place.steps)
    container[key] = new_value
    newline = newline_of(text)
    body = yaml_text.replace("\r\n", "\n").rstrip("\n")

    def indented(width, first=True):
        """The new text's lines moved right by `width` (not its first line when `first` is
        false: it goes after a key or a dash on a line that is already there)."""
        lines = body.split("\n")
        moved = [" " * width + line if line.strip() else "" for line in lines]
        if not first:
            moved[0] = lines[0]
        return "\n".join(moved)

    candidates = []  # (start, end, replacement), tried in order
    if place.key is not None and place.node.start_mark.line == place.key.start_mark.line:
        # The old value begins on its key's line: the new one goes there as it is when that
        # reads back (one line, or a [...] or {...} over lines); else on lines of its own.
        candidates.append((start, end, body))
        colon = text.index(":", place.key.end_mark.index) + 1
        candidates.append((colon, end, "\n" + indented(place.key.start_mark.column + 2)))
    else:
        candidates.append((start, end, indented(column, start == line_start(text, start))))
    for begin, finish, replacement in candidates:
        result = text[:begin] + replacement.replace("\n", newline) + text[finish:]
        try:
            _, after = compose(result)
        except EditError:
            continue
        if same(after, expected):
            return result
    raise EditError(f"{dotted}: the new block does not read back as intended in its place")


# ==================================================================================================
# Comparing values exactly
# ==================================================================================================
def same(a, b):
    """Equal values of the same types (1, 1.0 and true differ), mappings in the same key order."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return list(a) == list(b) and all(same(a[key], b[key]) for key in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) and math.isnan(a):
        return math.isnan(b)
    return a == b


def first_difference(a, b, where=""):
    """Where two values first differ, in words (for EditError)."""
    if type(a) is not type(b):
        return f"{where or 'the file'}: {type(a).__name__} became {type(b).__name__}"
    if isinstance(a, dict):
        if list(a) != list(b):
            return f"{where or 'the file'}: keys {list(a)} became {list(b)}"
        for key in a:
            if not same(a[key], b[key]):
                return first_difference(a[key], b[key], f"{where}.{key}" if where else str(key))
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{where}: {len(a)} items became {len(b)}"
        for position, (x, y) in enumerate(zip(a, b)):
            if not same(x, y):
                return first_difference(x, y, f"{where}.{position}")
    return f"{where}: {a!r:.80} became {b!r:.80}"
