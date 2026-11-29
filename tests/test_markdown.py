from __future__ import annotations

from obsidian_common import markdown as md
from conftest import write_note


def test_parse_frontmatter_valid_missing_unterminated_and_invalid():
    note = md.parse_frontmatter("---\ntype: concept\ntags:\n  - rag\n---\n# Title\nBody\n")
    assert note.meta_error is None
    assert note.meta == {"type": "concept", "tags": ["rag"]}
    assert note.body_start_line == 6
    assert note.body.startswith("# Title")

    plain = md.parse_frontmatter("# Only heading\nText\n")
    assert plain.meta == {}
    assert plain.meta_error is None
    assert plain.body_start_line == 1

    unterm = md.parse_frontmatter("---\ntype: concept\nno closing delimiter")
    assert unterm.meta_error is not None
    assert unterm.meta == {}

    broken = md.parse_frontmatter("---\ntype: [unclosed\n---\nBody\n")
    assert broken.meta_error is not None
    assert broken.meta == {}


def test_parse_headings_ignores_fences_and_handles_skipped_levels():
    body = (
        "## First\n"
        "```python\n"
        "# not a heading\n"
        "## also not\n"
        "```\n"
        "#### Deep\n"
        "## Second\n"
        "### Child\n"
    )
    headings = md.parse_headings(body, body_start_line=1)
    assert [(h.level, h.title, h.path) for h in headings] == [
        (2, "First", ("First",)),
        (4, "Deep", ("First", "Deep")),
        (2, "Second", ("Second",)),
        (3, "Child", ("Second", "Child")),
    ]
    assert headings[0].line_start == 1
    assert headings[0].line_end == 7  # stops before '## Second'


def test_extract_wikilinks_skips_fenced_blocks_and_parses_syntax():
    text = (
        "Regular [[Note A]], alias [[Note B|B]], heading [[Note C#Sec]], "
        "block [[Note D#^blk1]], same-file [[#Local]], embed ![[Image.png]].\n"
        "```dataviewjs\n"
        "const fake = '[[${m.file.path}]]';\n"
        "```\n"
    )
    links = md.extract_wikilinks(text)
    assert [(l.target, l.anchor, l.is_block, l.alias, l.is_embed) for l in links] == [
        ("Note A", None, False, None, False),
        ("Note B", None, False, "B", False),
        ("Note C", "Sec", False, None, False),
        ("Note D", "blk1", True, None, False),
        ("", "Local", False, None, False),
        ("Image.png", None, False, None, True),
    ]


def test_extract_frontmatter_links_and_suti():
    raw = (
        "---\n"
        "type: concept\n"
        "moc:\n"
        "  - '[[MOC_RAG]]'\n"
        "canvas: '[[HUB_RAG.canvas]]'\n"
        "---\n"
        "## Суть\n\n"
        "Первое предложение. Второе предложение.\n\n"
        "## Детали\n\nТекст.\n"
    )
    parsed = md.parse_frontmatter(raw)
    fl = md.extract_frontmatter_links(parsed.meta)
    assert [(x.field, x.target) for x in fl] == [
        ("moc", "MOC_RAG"),
        ("canvas", "HUB_RAG.canvas"),
    ]
    headings = md.parse_headings(parsed.body, parsed.body_start_line)
    suti = md.extract_summary_suti(raw, headings)
    assert suti == "Первое предложение. Второе предложение."
    assert md.count_sentences(suti) == 2


def test_read_fragment_heading_children_block_lines_callouts_and_ambiguous(tmp_vault):
    vault, _ = tmp_vault
    write_note(
        vault,
        "notes/Sample.md",
        "---\ntype: concept\n---\n"
        "# Root\n\n"
        "## Alpha\n"
        "Alpha own text with [[#Beta]]. ^p1\n\n"
        "> [!warning] Watch out\n"
        "> Important detail\n\n"
        "### Example\n"
        "Alpha example.\n\n"
        "#### Nested\n"
        "Deep nested.\n\n"
        "## Beta\n"
        "### Example\n"
        "Beta example.\n",
    )

    # Own text only (stops before ### Example)
    r_own = md.read_fragment(vault, "notes/Sample.md", heading_query="Alpha")
    assert r_own.status == "resolved"
    assert "Alpha own text" in r_own.text
    assert "Alpha example" not in r_own.text
    assert len(r_own.callouts) == 1
    assert r_own.callouts[0].type == "warning"
    assert r_own.internal_refs_outside_range == ["#Beta"]

    # Include children depth=1 includes ### Example but not #### Nested
    r_child = md.read_fragment(
        vault, "notes/Sample.md", heading_query="Alpha", include_children=True, child_depth=1
    )
    assert "Alpha example." in r_child.text
    assert "Deep nested." not in r_child.text

    # Ambiguous heading returns needs_context; disambiguated with 'Parent > Child' resolves
    r_amb = md.read_fragment(vault, "notes/Sample.md", heading_query="Example")
    assert r_amb.status == "needs_context"
    assert len(r_amb.candidates) == 2

    r_dis = md.read_fragment(vault, "notes/Sample.md", heading_query="Beta > Example")
    assert r_dis.status == "resolved"
    assert "Beta example." in r_dis.text

    # Block ID resolution
    r_blk = md.read_fragment(vault, "notes/Sample.md", block_id="p1")
    assert r_blk.status == "resolved"
    assert "^p1" in r_blk.text

    # Line range + max_chars truncation
    r_trunc = md.read_fragment(vault, "notes/Sample.md", line_range=(1, 10), max_chars=15)
    assert r_trunc.status == "resolved"
    assert r_trunc.truncated is True
    assert len(r_trunc.text) == 15

    # Missing file
    assert md.read_fragment(vault, "notes/Missing.md").status == "not_found"
