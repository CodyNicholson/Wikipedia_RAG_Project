from pipeline.chunking import MAX_WORDS, chunk_article
from pipeline.extract import article_url, parse_pages
from pipeline.wikitext import is_disambiguation, wikitext_to_sections

from app.search import keywords

SAMPLE = """{{Short description|Capital of France}}
{{Infobox settlement
| name = Paris
| population = 2,102,650
}}
'''Paris''' ({{IPA|fr|paʁi}}) is the [[capital city|capital]] and largest city of [[France]].<ref>{{cite web|url=http://x|title=Pop}}</ref>
It covers {{convert|105|km2|sqmi}} and was founded {{circa|250 BC}}.<!-- hidden -->
[[File:Paris.jpg|thumb|The Eiffel Tower]]

== History ==
The [[Parisii (Gaul)|Parisii]] settled the area. She was born on {{birth date|1950|3|7}}.
{| class="wikitable"
| a || b
|}
* The [[Louvre]] opened in 1793.

== See also ==
* [[List of cities]]

== References ==
{{reflist}}
[[Category:Capitals in Europe]]
[[fr:Paris]]
"""


def test_wikitext_keeps_prose_and_drops_markup():
    sections = wikitext_to_sections(SAMPLE)
    assert [s.heading for s in sections] == ["", "History"]
    lead = sections[0].text
    assert lead.startswith("Paris is the capital and largest city of France.")
    assert "105 km2" in lead and "c. 250 BC" in lead
    for junk in ("Infobox", "cite web", "hidden", "File:", "Eiffel", "IPA", "{{", "[["):
        assert junk not in lead
    history = sections[1].text
    assert "Parisii settled the area" in history
    assert "7 March 1950" in history
    assert "The Louvre opened in 1793." in history
    assert "wikitable" not in history and "a || b" not in history
    joined = " ".join(s.text for s in sections)
    assert "List of cities" not in joined and "Category" not in joined and "fr:Paris" not in joined


def test_disambiguation_detection():
    assert is_disambiguation("'''Mercury''' may refer to:\n* [[Mercury (planet)]]\n{{disambiguation}}")
    assert is_disambiguation("x\n{{Disambiguation|geo}}")
    assert not is_disambiguation(SAMPLE)


def test_parse_pages_reads_dump_xml():
    xml = b"""<page><title>Paris</title><ns>0</ns><id>22989</id>
      <revision><id>1</id><text bytes="10" xml:space="preserve">'''Paris''' is a city.</text></revision></page>
      <page><title>Talk:Paris</title><ns>1</ns><id>5</id><revision><text>hi</text></revision></page>
      <page><title>Paree</title><ns>0</ns><id>6</id><redirect title="Paris" />
      <revision><text>#REDIRECT [[Paris]]</text></revision></page>"""
    pages = list(parse_pages(xml))
    assert pages[0] == (22989, 0, "Paris", False, "'''Paris''' is a city.")
    assert pages[1][1] == 1
    assert pages[2][3] is True


def test_article_url():
    assert article_url("Paris") == "https://en.wikipedia.org/wiki/Paris"
    assert article_url("AC/DC (band)") == "https://en.wikipedia.org/wiki/AC/DC_(band)"
    assert article_url("Sigur Rós") == "https://en.wikipedia.org/wiki/Sigur_R%C3%B3s"


def test_chunking_packs_paragraphs_and_splits_long_ones():
    para = " ".join(["word"] * 60)
    long_para = ". ".join(" ".join(["Long"] * 20) for _ in range(30)) + "."
    passages = chunk_article([
        {"heading": "", "text": f"{para}\n{para}\n{para}"},
        {"heading": "Big", "text": long_para},
    ])
    assert passages[0].section == "" and len(passages[0].text.split()) == 120
    assert all(len(p.text.split()) <= MAX_WORDS for p in passages)
    assert sum(1 for p in passages if p.section == "Big") >= 3


def test_keywords_drop_stopwords_and_query_syntax():
    assert keywords("Who was the first president of the United States?") == \
        ["first", "president", "united", "states"]
    assert keywords('title:foo AND "bar"') == ["title", "foo", "bar"]
    assert keywords("Who is The Who?") == ["who", "is", "the", "who"]


def test_strip_templates_keeps_rendered_ones_and_nesting():
    from pipeline.wikitext import strip_templates
    text = "A {{Infobox x|a={{nowrap|b}}|c=d}}B {{convert|5|km}} C {{cite web|u={{x}}}}D {{lang-fr|Oui}}"
    assert strip_templates(text) == "A B {{convert|5|km}} C D {{lang-fr|Oui}}"
    assert strip_templates("broken {{x|y") == "broken {{x|y"


def test_definition_list_lines_stay_separate():
    sections = wikitext_to_sections("Intro text here.\n; Term\n: Definition of the term.\nMore.")
    lines = [l for l in sections[0].text.split("\n") if l]
    assert lines == ["Intro text here.", "Term", "Definition of the term.", "More."]
