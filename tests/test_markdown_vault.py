import frontmatter

from myutils.markdown.vault import Note


def make_note(tmp_path, content):
    path = tmp_path / "note.md"
    path.write_text(frontmatter.dumps(frontmatter.Post(content)), encoding="utf-8")
    return Note(str(path))


def test_replace_heading_content_removes_old_body_and_keeps_next_section(tmp_path):
    note = make_note(
        tmp_path,
        "# MyProgress\nold raw data\n## old subsection\nold detail\n"
        "# YouTube視聴履歴\nkeep this section\n",
    )

    note.replace_heading_content("MyProgress", "## YouTube視聴履歴\nnew summary")

    assert note.content == (
        "# MyProgress\n## YouTube視聴履歴\nnew summary\n"
        "# YouTube視聴履歴\nkeep this section"
    )


def test_replace_heading_content_replaces_until_end_of_file(tmp_path):
    note = make_note(tmp_path, "# MyProgress\nold data\n### nested\nold detail")

    note.replace_heading_content("MyProgress", "new summary")

    assert note.content == "# MyProgress\nnew summary"


def test_replace_heading_content_appends_when_heading_is_missing(tmp_path):
    note = make_note(tmp_path, "# Introduction\nkeep")

    note.replace_heading_content("MyProgress", "new summary")

    assert note.content == "# Introduction\nkeep\n\n## MyProgress\nnew summary"


def test_replace_heading_content_preserves_hash_prefixed_plain_text(tmp_path):
    note = make_note(tmp_path, "# MyProgress\nold data\n#not a heading\nold detail\n# Next\nkeep")

    note.replace_heading_content("MyProgress", "new summary")

    assert note.content == "# MyProgress\nnew summary\n# Next\nkeep"
