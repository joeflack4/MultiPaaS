"""A page of Markdown as the search needs it: cleaned of HTML, cut into sections with GitHub's anchors, and those into passages."""
import re
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

PASSAGE = 900  # Characters, about
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
CODE = re.compile(r"(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\1(?!`)", re.DOTALL)  # Inline, not over a blank line
ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
# A link or an image. One level of brackets in the words, so that a linked image is one link
LINK = re.compile(r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\([ \t]*<?((?:[^()\s<>]|\([^()\s]*\))*)>?(?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'))?[ \t]*\)")
ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]")
RULE = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")  # Under a table's header
REFERENCE = re.compile(r"^ {0,3}\[([^\]^][^\]]*)\]:[ \t]*<?([^\s>]+)>?(?:[ \t]+[\"'(].*)?[ \t]*$", re.MULTILINE)
_MASK = re.compile("\x00(\\d+)\x00")


@dataclass
class Section:
    anchor: str  # Empty for the text before the first heading
    heading: str
    level: int
    parent: Optional[int]  # Its place in the list
    breadcrumb: List[str]
    markdown: str  # With its heading
    body: str  # Without it


def _mask(text: str) -> Tuple[str, Callable[[str], str]]:
    """Code is set aside, so that nothing in it is taken for a heading, a tag or a link."""
    kept: List[str] = []

    def keep(code: str) -> str:
        kept.append(code)
        return f"\x00{len(kept) - 1}\x00"

    lines, block, fence = [], [], ""
    for line in text.split("\n"):
        found = FENCE.match(line)
        if fence:
            block.append(line)
            if found and found[1].startswith(fence) and not line.strip().strip(fence[0]):
                lines.append(keep("\n".join(block)))
                block, fence = [], ""
        elif found:
            block, fence = [line], found[1]
        else:
            lines.append(line)
    if fence:  # Never closed: it's code to the end
        lines.append(keep("\n".join(block)))
    masked = CODE.sub(lambda m: keep(m[0]), "\n".join(lines))

    def unmask(value: str) -> str:
        while _MASK.search(value):
            value = _MASK.sub(lambda m: kept[int(m[1])], value)
        return value

    return masked, unmask


def _attribute(tag: str, name: str) -> str:
    found = re.search(rf"\b{name}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'>]+))", tag, re.IGNORECASE)
    return next((one for one in found.groups() if one is not None), "") if found else ""


def _image(tag: re.Match) -> str:
    src = _attribute(tag[0], "src").replace(" ", "%20").replace("(", "%28").replace(")", "%29")
    alt = " ".join(_attribute(tag[0], "alt").split()).replace("[", "(").replace("]", ")")
    return f"![{alt}]({src})" if src else alt


def _details(block: re.Match) -> str:
    inside, summary = block[1], ""
    found = re.search(r"<summary\b[^>]*>(.*?)</summary>", inside, re.IGNORECASE | re.DOTALL)
    if found:
        summary = " ".join(re.sub(r"<[^<>]*>", "", found[1]).split())
        inside = inside[:found.start()] + inside[found.end():]
    if summary.lower().startswith("video"):  # A list of recordings says nothing that can be searched or quoted
        return ""
    return f"\n\n**{summary}**\n\n{inside.strip()}\n\n" if summary else f"\n\n{inside.strip()}\n\n"


def clean(text: str) -> str:
    """Without the HTML: images become Markdown's, folded parts are opened (those with videos are dropped), other tags go."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    masked, unmask = _mask(text)
    masked = re.sub(r"<!--.*?(?:-->|\Z)", "", masked, flags=re.DOTALL)
    masked = re.sub(r"<img\b(?:\"[^\"]*\"|'[^']*'|[^<>\"'])*>", _image, masked, flags=re.IGNORECASE)
    inner = re.compile(r"<details\b[^>]*>((?:(?!<details\b).)*?)</details>", re.IGNORECASE | re.DOTALL)
    while inner.search(masked):  # From the inside out
        masked = inner.sub(_details, masked)
    masked = re.sub(r"<br\s*/?>", " ", masked, flags=re.IGNORECASE)
    masked = re.sub(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s(?:\"[^\"]*\"|'[^']*'|[^<>\"'])*)?/?>", "", masked)
    # [words][name] and its definition become one link
    names = {name.lower(): target for name, target in REFERENCE.findall(masked)}
    if names:
        masked = REFERENCE.sub("", masked)
        masked = re.sub(r"(!?)\[([^\[\]]+)\]\[([^\[\]]*)\]",
                        lambda m: f"{m[1]}[{m[2]}]({names[key]})" if (key := (m[3] or m[2]).lower()) in names else m[0], masked)
    return unmask(re.sub(r"\n[ \t]*(?:\n[ \t]*)+\n", "\n\n", masked)).strip("\n")


def plain(text: str) -> str:
    """Links and images as their words."""
    masked, unmask = _mask(text)
    while LINK.search(masked):
        masked = LINK.sub(lambda m: m[2], masked)
    return unmask(masked)


def only_links(text: str) -> bool:
    """Nothing but links to other places, like a list under "See also": it answers nothing itself."""
    masked, _ = _mask(text)
    left, found = LINK.subn("", masked)
    return found > 0 and "\x00" not in left and not re.search(r"[^\W_]", re.sub(r"(?m)^[ \t]*\d{1,9}[.)]", "", left))


def without_marks(text: str) -> str:
    """For a plain text field: the words of bold, italics, code, links and headings."""
    text = re.sub(r"(?m)^ {0,3}#{1,6}[ \t]+", "", plain(text))
    text = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])", r"\1", text)
    return re.sub(r"(?<!`)`([^`\n]+)`(?!`)", r"\1", text)


def heading_text(markdown: str) -> str:
    """A heading as it reads."""
    text = plain(markdown)
    text = re.sub(r"(`+)(.*?)\1", r"\2", text)
    text = re.sub(r"(?<!\w)(_{1,2})(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", text)
    return re.sub(r"\*+|~~|\\(?=[^\w\s])", "", text).strip()


def anchor_of(heading: str, used: set) -> str:
    """GitHub's: small letters, hyphens for spaces, other signs gone, and -1, -2 for the same again."""
    base = re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
    anchor, n = base, 0
    while anchor in used:
        n += 1
        anchor = f"{base}-{n}"
    used.add(anchor)
    return anchor


def split(markdown: str, title: str) -> List[Section]:
    """`markdown` as `clean` left it."""
    masked, unmask = _mask(markdown)
    lines = masked.split("\n")
    heads: List[Tuple[int, int, int, str]] = []  # First line, first line after it, level, text
    for i, line in enumerate(lines):
        if found := ATX.match(line):
            heads.append((i, i + 1, len(found[1]), unmask(found[2] or "")))
        elif (found := SETEXT.match(line)) and i and lines[i - 1].strip() and not re.match(r"^\s*(?:[|>#\x00]|[-*+] |\d+[.)] |[=-]+\s*$)", lines[i - 1]) \
                and (i == 1 or not lines[i - 2].strip() or ATX.match(lines[i - 2])):
            heads.append((i - 1, i + 1, 1 if found[1][0] == "=" else 2, unmask(lines[i - 1].strip())))

    def text(first: int, end: int) -> str:
        return unmask("\n".join(lines[first:end])).strip("\n")

    used, sections, open_ = {""}, [], []  # "" is the preamble's
    start = heads[0][0] if heads else len(lines)
    if before := text(0, start):
        sections.append(Section("", title, 1, None, [title], before, before))
    for n, (first, after, level, raw) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        heading = heading_text(raw)
        while open_ and sections[open_[-1]].level >= level:
            open_.pop()
        parent = open_[-1] if open_ else None
        trail = sections[parent].breadcrumb if parent is not None else [title]
        breadcrumb = trail if heading.casefold() == trail[-1].casefold() else [*trail, heading]
        sections.append(Section(anchor_of(heading, used), heading, level, parent, breadcrumb, text(first, end), text(after, end)))
        open_.append(len(sections) - 1)
    return sections


def _blocks(body: str) -> List[Tuple[str, str]]:
    """Paragraphs, list items, table rows and blocks of code, each with its table's header ("" outside a table)."""
    masked, unmask = _mask(body)
    lines, found, open_ = masked.split("\n"), [], []  # found: (text, header)

    def close() -> None:
        if open_:
            found.append((unmask("\n".join(open_)), ""))
            open_.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        if "|" in line and i + 1 < len(lines) and "|" in lines[i + 1] and RULE.match(lines[i + 1]):
            close()
            header = unmask(f"{line}\n{lines[i + 1]}")
            i += 2
            rows = 0
            while i < len(lines) and "|" in lines[i]:
                found.append((unmask(lines[i]), header))
                i, rows = i + 1, rows + 1
            if not rows:
                found.append((header, ""))
            continue
        if not line.strip():
            close()
        elif ITEM.match(line):
            close()
            open_.append(line)
        else:
            open_.append(line)
        i += 1
    close()
    return found


def _cut(text: str, limit: int) -> List[str]:
    """A long block, at a line, a sentence or a space."""
    pieces = []
    while len(text) > limit:
        ends = [m.end() for m in re.finditer(r"\n|(?<=[.!?。])\s", text[:limit])]
        at = next((end for end in reversed(ends) if end > limit // 3), 0) or text.rfind(" ", limit // 3, limit) + 1 or limit
        pieces.append(text[:at].rstrip())
        text = text[at:]
    return [*pieces, text] if text.strip() else pieces


def passages(body: str) -> List[str]:
    """A section's text in pieces of up to about 900 characters. A table that is split keeps its header row in each."""
    done: List[str] = []
    text, table, item = "", "", False
    for block, header in _blocks(plain(body)):
        for piece in _cut(block, PASSAGE - (len(header) + 1 if header else 0) if len(header) < PASSAGE // 2 else PASSAGE):
            listed = bool(ITEM.match(piece))
            joint = "\n" if (header and header == table) or (listed and item) else "\n\n"
            new = piece if not header or header == table else f"{header}\n{piece}"
            if text and len(text) + len(joint) + len(new) > PASSAGE:
                done.append(text)
                text, new = "", f"{header}\n{piece}" if header else piece
            text = f"{text}{joint}{new}" if text else new
            table, item = header, listed
    return [*done, text] if text.strip() else done


def links(markdown: str) -> List[Tuple[str, str]]:
    """(words, target) of each link that isn't an image."""
    masked, unmask = _mask(markdown)
    found: List[Tuple[str, str]] = []

    def look(text: str) -> None:
        for m in LINK.finditer(text):
            if not m[1]:
                found.append((unmask(m[2]), m[3]))
            look(m[2])

    look(masked)
    return found


def rewrite(markdown: str, link: Callable[[str], Optional[str]], image: Callable[[str], Optional[str]]) -> str:
    """Each target as `link` or `image` say. None: a link keeps only its words, and an image goes."""
    masked, unmask = _mask(markdown)

    def one(m: re.Match) -> str:
        words = LINK.sub(one, m[2])
        target = (image if m[1] else link)(m[3])
        if target is None:
            return "" if m[1] else words
        return f"{m[1]}[{words}]({target.replace(' ', '%20').replace('(', '%28').replace(')', '%29')})"

    return unmask(LINK.sub(one, masked))


def cut_at_line(text: str, limit: int = 1500) -> str:
    if len(text) <= limit:
        return text
    at = text.rfind("\n", 0, limit + 1)
    cut = text[:at if at > limit // 2 else limit].rstrip()
    fences = [line for line in cut.split("\n") if FENCE.match(line)]
    return f"{cut}\n{FENCE.match(fences[-1])[1]}" if len(fences) % 2 else cut
