"""Turns MediaWiki wikitext into plain text split by section.

Wikitext is mostly templates, references and markup. For retrieval we keep the prose a reader
sees: paragraph text, link labels, list items and headings. We drop references, infoboxes and
other templates, tables, images, categories and the end-matter sections (References, External
links, ...), which add noise to search results.

A handful of inline templates carry words that belong in the sentence ({{convert|5|km}},
{{lang|fr|Paris}}, {{nowrap|...}}); those are rendered, every other template is dropped.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

import mwparserfromhell
from mwparserfromhell.nodes import (
    Argument,
    Comment,
    ExternalLink,
    Heading,
    HTMLEntity,
    Tag,
    Template,
    Text,
    Wikilink,
)

# Sections after which an article only has citations, link lists and navigation.
END_SECTIONS = {
    "references", "notes", "footnotes", "citations", "sources", "bibliography",
    "external links", "further reading", "see also", "notes and references",
    "references and notes", "works cited", "general references", "explanatory notes",
    "primary sources", "secondary sources", "literature", "selected bibliography",
}

# Tags whose whole content is dropped.
DROP_TAGS = {
    "ref", "references", "gallery", "math", "chem", "ce", "timeline", "score", "imagemap",
    "syntaxhighlight", "source", "graph", "mapframe", "maplink", "templatedata", "table",
    "noinclude", "includeonly", "templatestyles", "hiero", "inputbox", "categorytree",
}

# Link namespaces that are not article text.
DROP_LINK_PREFIXES = {
    "file", "image", "category", "media", "wikt", "wiktionary", "commons", "s", "wikisource",
    "q", "wikiquote", "v", "voy", "n", "b", "special", "help", "portal", "template", "wp",
    "wikipedia", "user", "talk", "draft", "module", "mw", "meta", "d", "species",
}

DISAMBIGUATION_TEMPLATES = {
    "disambiguation", "disambig", "dab", "disamb", "hndis", "geodis", "set index article",
    "surname", "given name", "human name disambiguation", "place name disambiguation",
    "school disambiguation", "letter-numbercombdisambig", "mil-unit-dis", "species latin name disambiguation",
}

# Inline templates whose first unnamed argument is the visible text.
FIRST_ARG_TEMPLATES = {
    "nowrap", "nobr", "small", "smaller", "big", "large", "em", "strong", "abbr", "lang-sym",
    "sic", "nbsp", "keypress", "code", "mono", "tooltip", "visible anchor", "vanchor",
    "angle bracket", "linktext", "sclass", "highlight", "nowrap begin", "smallcaps", "sc",
    "bold", "italic", "transliteration", "transl", "korean", "script", "wikt-lang", "noitalic",
    "uss", "hms", "ship", "lang-rtl", "ill", "interlanguage link", "illm", "tl", "math", "mvar",
    "var", "val",
}

# Every template name _render_template turns into text (the "lang-xx" family is matched by
# prefix). strip_templates removes all others before parsing.
RENDERED_TEMPLATES = FIRST_ARG_TEMPLATES | {
    "convert", "cvt", "birth date", "death date", "birth date and age", "death date and age",
    "start date", "end date", "dob", "start date and age", "date", "circa", "c.", "frac",
    "fraction", "ndash", "snd", "spaced ndash", "–", "mdash", "spaced en dash", "—", "'",
    "' \"", "okina", "as of", "us$", "usd", "abbrlink", "abbr link", "blockquote", "quote",
    "quotation", "cquote", "quote box", "=",
}

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]

_REF_RE = re.compile(r"<ref[^>/]*?/>|<ref[^>]*?>.*?</ref\s*>", re.IGNORECASE | re.DOTALL)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_HEADING_RE = re.compile(r"^(={2,6})\s*(.*?)\s*\1\s*$", re.MULTILINE)
_EMPTY_BRACKETS_RE = re.compile(r"\([ \t]*[,;:]*[ \t]*\)|\[[ \t]*\]")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([,.;:!?)\]])")
_OPEN_PAREN_SPACE_RE = re.compile(r"([(\[])[ \t]+")
_LEADING_PUNCT_IN_PAREN_RE = re.compile(r"\([ \t]*[,;][ \t]*")
_MULTISPACE_RE = re.compile(r"[ \t ]+")
_MULTINEWLINE_RE = re.compile(r"\n{3,}")
_TABLE_RE = re.compile(r"^\{\|.*?^\|\}", re.MULTILINE | re.DOTALL)

# An article above this many characters of wikitext is cut, so one giant list page can't
# stall a worker (mwparserfromhell is roughly linear but slow on deep template nesting).
MAX_WIKITEXT_CHARS = 400_000


@dataclass
class Section:
    heading: str
    text: str


def is_disambiguation(wikitext: str) -> bool:
    for m in re.finditer(r"\{\{\s*([^|}]+?)\s*[|}]", wikitext[-3000:]):
        if m.group(1).strip().lower().replace("_", " ") in DISAMBIGUATION_TEMPLATES:
            return True
    return False


def _template_name(t: Template) -> str:
    return str(t.name).strip().lower().replace("_", " ")


def _positional(t: Template) -> list[str]:
    return [str(p.value).strip() for p in t.params if not p.showkey]


def _render_template(t: Template) -> str:
    name = _template_name(t)
    args = _positional(t)
    if name in FIRST_ARG_TEMPLATES:
        return _render_fragment(args[0]) if args else ""
    if name == "lang" or name.startswith("lang-"):
        # {{lang|fr|text}} -> text ; {{lang-fr|text}} -> text
        idx = 1 if name == "lang" else 0
        return _render_fragment(args[idx]) if len(args) > idx else ""
    if name in ("convert", "cvt"):
        # {{convert|5|km|mi}} -> "5 km" ; {{convert|5|to|10|km}} -> "5 to 10 km"
        if len(args) >= 4 and args[1] in ("to", "-", "–", "and", "or", "by", "x", "×"):
            return f"{args[0]} {args[1]} {args[2]} {args[3]}"
        if len(args) >= 2:
            return f"{args[0]} {args[1]}"
        return args[0] if args else ""
    if name in ("birth date", "death date", "birth date and age", "death date and age",
                "start date", "end date", "dob", "start date and age", "date"):
        nums = [a for a in args if a.isdigit()]
        if len(nums) >= 3 and 1 <= int(nums[1]) <= 12:
            return f"{int(nums[2])} {MONTHS[int(nums[1]) - 1]} {nums[0]}"
        if nums:
            return nums[0]
        return ""
    if name in ("circa", "c."):
        return f"c. {args[0]}" if args else "c."
    if name in ("frac", "fraction"):
        return "/".join(args)
    if name in ("ndash", "snd", "spaced ndash", "–"):
        return " – "
    if name in ("mdash", "spaced en dash", "—"):
        return " — "
    if name in ("'", "' \""):
        return "'"
    if name == "=":
        return "="
    if name in ("okina",):
        return "ʻ"
    if name == "as of":
        return f"As of {args[0]}" if args else ""
    if name in ("us$", "usd"):
        return f"US${args[0]}" if args else "US$"
    if name in ("inflation", "formatprice", "format price"):
        return ""
    if name in ("abbrlink", "abbr link"):
        return args[0] if args else ""
    if name in ("blockquote", "quote", "quotation", "cquote", "quote box"):
        for p in t.params:
            if str(p.name).strip() in ("1", "text", "quote"):
                return "\n" + _render_fragment(str(p.value)) + "\n"
        return ""
    return ""


_BRACES_RE = re.compile(r"\{\{|\}\}")
_TEMPLATE_NAME_RE = re.compile(r"\{\{\s*([^|{}\n]*)")


def _kept_template(name: str) -> bool:
    name = name.strip().lower().replace("_", " ")
    return (name in RENDERED_TEMPLATES or name.startswith("lang-") or name.startswith("lang|")
            or name == "lang")


def strip_templates(text: str) -> str:
    """Removes every top-level {{template}} that _render_template would drop anyway.

    Walks only the brace pairs (C-speed regex), so infoboxes, citations and navboxes never
    reach mwparserfromhell, whose Python node builder is the slowest part of extraction.
    Unbalanced braces leave the rest of the text untouched.
    """
    out: list[str] = []
    depth, start, last = 0, 0, 0
    for m in _BRACES_RE.finditer(text):
        if m.group() == "{{":
            if depth == 0:
                start = m.start()
            depth += 1
        elif depth:
            depth -= 1
            if depth == 0:
                name_m = _TEMPLATE_NAME_RE.match(text, start)
                if not (name_m and _kept_template(name_m.group(1))):
                    out.append(text[last:start])
                    last = m.end()
    out.append(text[last:])
    return "".join(out)


def _render_fragment(text: str) -> str:
    return _render(mwparserfromhell.parse(text))


def _render(code) -> str:
    out: list[str] = []
    for node in code.nodes:
        if isinstance(node, Text):
            out.append(node.value)
        elif isinstance(node, Wikilink):
            target = str(node.title).strip()
            prefix = target.lstrip(":").split(":", 1)[0].strip().lower() if ":" in target else ""
            if prefix in DROP_LINK_PREFIXES or (prefix and len(prefix) <= 3 and prefix.isalpha()
                                                 and target.startswith(prefix)):
                # Files, categories, interwiki/interlanguage links (e.g. [[fr:Paris]])
                continue
            if node.text is not None:
                out.append(_render(node.text))
            else:
                out.append(target.lstrip(":").split("#", 1)[0] or target.lstrip(":#"))
        elif isinstance(node, ExternalLink):
            if node.title is not None:
                out.append(_render(node.title))
        elif isinstance(node, Template):
            out.append(_render_template(node))
        elif isinstance(node, Tag):
            tag = str(node.tag).strip().lower()
            if tag in DROP_TAGS:
                continue
            if tag == "br":
                out.append("\n")
            elif tag in ("li", "dt", "dd") and node.wiki_markup:
                out.append("\n")
            elif tag == "hr":
                out.append("\n")
            elif node.contents is not None:
                out.append(_render(node.contents))
        elif isinstance(node, HTMLEntity):
            out.append(node.normalize())
        elif isinstance(node, Heading):
            out.append("\n" + _render(node.title).strip() + "\n")
        elif isinstance(node, (Comment, Argument)):
            continue
        else:
            out.append(str(node))
    return "".join(out)


def _tidy(text: str) -> str:
    text = html.unescape(text)
    text = text.replace("'''", "").replace("''", "")
    # Whole-text regex passes (one C call each, not one per line).
    for _ in range(2):
        text = _EMPTY_BRACKETS_RE.sub("", text)
        text = _LEADING_PUNCT_IN_PAREN_RE.sub("(", text)
    text = _MULTISPACE_RE.sub(" ", text)
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    text = _OPEN_PAREN_SPACE_RE.sub(r"\1", text)
    lines = []
    for line in text.split("\n"):
        # Leftover list markers, table rows and magic words
        line = line.strip().lstrip("*#:;").strip()
        if (not line or line.startswith(("{|", "|", "!", "__"))
                or not any(ch.isalnum() for ch in line)):
            lines.append("")
        else:
            lines.append(line)
    return _MULTINEWLINE_RE.sub("\n\n", "\n".join(lines)).strip()


def wikitext_to_sections(wikitext: str) -> list[Section]:
    """Plain-text sections of an article. The lead section has heading ""."""
    text = wikitext[:MAX_WIKITEXT_CHARS]
    # Cheap regex passes first: they remove most of the bytes mwparserfromhell would
    # otherwise have to tokenize.
    text = _COMMENT_RE.sub("", text)
    text = _REF_RE.sub("", text)
    text = _TABLE_RE.sub("", text)
    text = strip_templates(text)

    # Split on level-2..6 headings with a regex (headings inside templates are rare), so each
    # section is parsed on its own and end-matter is skipped without being parsed at all.
    parts: list[tuple[str, str]] = []
    last_end, heading = 0, ""
    for m in _HEADING_RE.finditer(text):
        parts.append((heading, text[last_end:m.start()]))
        heading, last_end = m.group(2), m.end()
    parts.append((heading, text[last_end:]))

    sections: list[Section] = []
    for raw_heading, body in parts:
        clean_heading = _tidy(_render_fragment(raw_heading)) if raw_heading else ""
        if clean_heading.lower().strip(" :") in END_SECTIONS:
            # Everything below a top-level end-matter heading is end-matter too.
            break
        body_text = _tidy(_render_fragment(body))
        if body_text:
            sections.append(Section(clean_heading, body_text))
    return sections
