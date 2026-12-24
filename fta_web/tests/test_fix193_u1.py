"""Save and Save As tell the page the metadata the document now holds, and the page's
catalogs carry the texts of a top-event value that the document's limits cut short.
"""
import json
import re
from pathlib import Path

from fta_web.tests.test_api_files import (DOCUMENT, body, client, dumps, post,  # noqa: F401
                                          sandbox)

REPO_ROOT = Path(__file__).resolve().parents[2]
JS = REPO_ROOT / "fta_web" / "static" / "js"


def _open_without_date(client, sandbox):
    document = dict(DOCUMENT)
    document["date"] = ""
    path = sandbox / "nodate.json"
    path.write_text(dumps(document), encoding="utf-8")
    assert post(client, "/api/file/open", {"path": str(path)}).status_code == 200
    return path


def test_save_answers_with_the_date_it_filled_in(client, sandbox):
    _open_without_date(client, sandbox)

    answer = body(post(client, "/api/file/save", {}))

    assert answer["ok"] is True
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", answer["metadata"]["date"]), answer
    assert answer["metadata"]["title"] == DOCUMENT["title"]
    assert answer["metadata"]["mode"] in ("FTA", "ETA")


def test_save_as_answers_with_the_date_it_filled_in(client, sandbox):
    _open_without_date(client, sandbox)

    answer = body(post(client, "/api/file/save-as", {"path": str(sandbox / "copy.json")}))

    assert answer["ok"] is True
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", answer["metadata"]["date"]), answer
    written = json.loads((sandbox / "copy.json").read_text(encoding="utf-8"))
    assert written["date"] == answer["metadata"]["date"]


def test_the_limits_catalog_has_the_marks_in_both_languages():
    text = (JS / "i18n" / "limits.js").read_text(encoding="utf-8")
    assert "MCUB, truncated" in text and "MCUB、打ち切り" in text
    assert "n/a (incomplete)" in text and "n/a（不完全）" in text
    assert "order above {n}" in text and "次数 {n} 超" in text
    assert "more than {n} sets" in text and "件数 {n} 超" in text
    assert "probability below {n}" in text and "確率 {n} 未満" in text
    assert "./i18n/limits.js" in (JS / "main.js").read_text(encoding="utf-8")
