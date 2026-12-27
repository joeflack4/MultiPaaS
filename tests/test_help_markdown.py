"""The help assistant's splitter: sections with GitHub's anchors, passages, links, and the HTML that real pages hold."""
from agent_service.help import markdown

PAGE = """Intro before any heading.

# Farming

## Sowing

Seeds come from grass.

```bash
# not a heading
```

## Sowing

Again.

### Water & soil (fast!)

Near water.

Setext
------

Under it.
"""


def test_sections_and_anchors():
    found = markdown.split(PAGE, "Farming")
    assert [(s.anchor, s.heading, s.level) for s in found] == [
        ("", "Farming", 1), ("farming", "Farming", 1), ("sowing", "Sowing", 2), ("sowing-1", "Sowing", 2),
        ("water--soil-fast", "Water & soil (fast!)", 3), ("setext", "Setext", 2)]
    assert [s.breadcrumb for s in found][2:5] == [["Farming", "Sowing"], ["Farming", "Sowing"], ["Farming", "Sowing", "Water & soil (fast!)"]]
    assert "# not a heading" in found[2].markdown and found[2].markdown.startswith("## Sowing") and "##" not in found[2].body
    assert found[4].parent == 3 and found[0].markdown == "Intro before any heading."


def test_heading_words_make_the_anchor():
    found = markdown.split("## The `run_id` of [a run](x.md) is **new**\n\n## Über _alles_\n", "T")
    assert [s.anchor for s in found] == ["the-run_id-of-a-run-is-new", "über-alles"]


def test_passages_are_short_and_keep_a_tables_header():
    table = "| Thing | Cost |\n|---|---|\n" + "\n".join(f"| thing {n} | {'x' * 60} |" for n in range(40))
    items = "\n".join(f"- item {n} {'word ' * 30}" for n in range(12))
    found = markdown.passages(f"Short.\n\n{table}\n\n{items}\n\n{'A long sentence. ' * 120}")
    assert len(found) > 4 and all(len(one) <= markdown.PASSAGE for one in found)
    with_rows = [one for one in found if "| thing " in one]
    assert len(with_rows) > 1 and all("| Thing | Cost |\n|---|---|" in one for one in with_rows)
    assert all(f"thing {n} |" in "".join(found) for n in range(40))
    assert markdown.passages("") == []


def test_links_count_as_their_words_in_passages():
    assert markdown.passages("See [the farm](Farming.md#sowing) and ![a cow](cow.png). `[x](y)`") == ["See the farm and a cow. `[x](y)`"]


def test_links_are_rewritten_but_not_in_code():
    text = "[a](A.md) ![i](p.png) [![b](q.png)](B) `[c](C)` [gone](nope) [ref]\n"
    made = markdown.rewrite(text, lambda t: None if t == "nope" else f"/go/{t}", lambda s: None if s == "p.png" else f"/img/{s}")
    assert made == "[a](/go/A.md)  [![b](/img/q.png)](/go/B) `[c](C)` gone [ref]\n"
    assert markdown.links(text) == [("a", "A.md"), ("![b](q.png)", "B"), ("gone", "nope")]
    assert markdown.clean("[words][one]\n\n[one]: http://x.example/a") == "[words](http://x.example/a)"


def test_html_of_real_pages():
    page = """# Guide
<!-- hidden
note -->
<details>
<summary>Video</summary>

[watch](v.mp4)

</details>

<details>
  <summary><b>More</b> settings</summary>

```html
<img src="kept.png">
```
Inside<br>here, with `<b>` kept.

<details><summary>Video (1 min)</summary> [x](y) </details>
</details>

<img
  src="../media/x.png"
  alt="A picture"
  width="712">

<p align="center">Centred <sub>text</sub>, a <https://example.com> and 2 < 3.</p>
"""
    made = markdown.clean(page)
    assert "watch" not in made and "[x](y)" not in made and "hidden" not in made and "<p" not in made and "<sub>" not in made
    assert "**More settings**" in made and '<img src="kept.png">' in made and "`<b>` kept" in made
    assert "![A picture](../media/x.png)" in made and "Centred text, a <https://example.com> and 2 < 3." in made


def test_cut_at_a_line_and_close_the_code():
    text = "```\n" + "line\n" * 500 + "```"
    cut = markdown.cut_at_line(text)
    assert len(cut) <= 1505 and cut.endswith("line\n```")


def test_a_list_of_links_answers_nothing():
    assert markdown.only_links("- [Food](Food)\n- [Water and boats](Water#boats)")
    assert markdown.only_links("1. [Food](Food) · [Water](Water)")
    assert not markdown.only_links("- [Food](Food): what to eat")
    assert not markdown.only_links("Seeds come from grass.") and not markdown.only_links("")
    assert not markdown.only_links("[Food](Food) `code`")


def test_a_draft_is_plain_text():
    assert markdown.without_marks("## Hi\n\n**Delete** asks *first*, then `Enter`. See [Worlds](Making-Worlds).") == "Hi\n\nDelete asks first, then Enter. See Worlds."
    assert markdown.without_marks("- 2 * 3 * 4\n- snake_case_name, 5*") == "- 2 * 3 * 4\n- snake_case_name, 5*"
