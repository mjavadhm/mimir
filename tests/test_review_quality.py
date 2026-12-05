import json

import pytest

from mimir_pm_bot.application.review_quality import index_file, render_report


def test_index_rename_and_multiple_hunks():
    f = index_file(
        dict(
            filename="new",
            previous_filename="old",
            status="renamed",
            patch="@@ -4,2 +4,2 @@ fn\n context\n-old\n+new\n@@ -12,0 +13,1 @@\n+last",
        )
    )
    assert (f.before, f.after) == ("old", "new")
    assert [(h.removed, h.added) for h in f.hunks] == [([5], [5]), ([], [13])]
    assert not f.limitation


@pytest.mark.parametrize(
    ("status", "patch", "old", "new"),
    [
        ("added", "@@ -0,0 +1 @@\n+x", None, "x"),
        ("removed", "@@ -1 +0,0 @@\n-x", "x", None),
    ],
)
def test_one_sided_file(status, patch, old, new):
    entry = index_file(dict(filename="x", status=status, patch=patch))
    assert entry.limitation is None and (entry.before, entry.after) == (old, new)


def test_references_and_deduplication():
    f = index_file(dict(filename="x", patch="@@ -1 +1,2 @@\n old\n+new"))
    item = dict(
        file="x",
        side="head",
        line=2,
        claim="defect",
        condition="when",
        impact="effect",
        evidence="e",
    )

    def report(*items):
        return render_report(json.dumps(dict(findings=items, limitations=[])), [f], True)

    text = report(item, item)
    assert text.startswith("**نتیجهٔ ریویو**\n\n1 ایراد تأیید شد.")
    assert text.count("**defect**") == 1
    assert text.index("**اثر** · effect") < text.index("**شاهد** · e")
    assert "**شرط وقوع** · when" in text
    by_hunk = report(item | {"line": None, "hunk": f.hunks[0].header})
    assert "`x:2`" in by_hunk
    assert f.hunks[0].header not in by_hunk
    for invalid in (dict(file="z"), dict(side="base"), dict(line=1), dict(line=3), dict(impact="")):
        with pytest.raises(ValueError):
            report(item | invalid)
    with pytest.raises(ValueError):
        render_report("not json", [f], True)


@pytest.mark.parametrize("patch", [None, "Binary files a and b differ", "@@ -1 +1,3 @@\n-x\n+y"])
def test_incomplete_coverage(patch):
    f = index_file(dict(filename="x", patch=patch))
    assert f.limitation
    text = render_report('{"findings":[],"limitations":[]}', [f], False)
    assert "محدودیت" in text and "بررسی کامل شد" not in text
    assert "- `x` · " in text


def test_complete_review_without_findings():
    text = render_report('{"findings":[],"limitations":[]}', [], True)
    assert text == "**نتیجهٔ ریویو**\n\nبررسی کامل شد و ایرادی تأیید نشد."
