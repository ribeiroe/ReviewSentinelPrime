"""
Tests for importing a review protocol document into the Review Protocol
fields: Markdown, plain text and .docx, with different structures and in
English or Portuguese. Nothing is saved by the import.
"""
import io
import json
import zipfile

MD_TABLES = """# My SLR Protocol v1

## 1. Purpose and scope

The review maps how LLMs support certification work.

| Item | Value |
| --- | --- |
| Version | 1.0 |

## 3. Research questions and definitions

| RQ | Question | Internal note |
| --- | --- | --- |
| RQ1 | Which activities do LLMs support? | platform use cases |
| RQ2 | How is knowledge represented? | knowledge repo |

Definitions:

- LLM-based system: a system in which an LLM produces content.

```python
# Inclusion criteria inside code must be ignored
EC99 = "not a criterion"
```

## 8. Selection criteria

A study is included when it meets every inclusion criterion and no exclusion criterion.

### 8.1 Inclusion criteria

| ID | Criterion |
| --- | --- |
| IC1 | Written in English |
| IC2 | An LLM-based system produces a certification artefact |
| IC3 | Full text accessible after a reasonable attempt |

### 8.2 Exclusion criteria, in order of application

| Code | Exclude when | Examples and notes |
| --- | --- | --- |
| EC1 | AI is the object being assured | ML safety cases. Exception: keep continuous assurance processes |
| EC2 | Full text unavailable | Only at full-text stage |

### 8.3 Tags for included studies

| Tag | Meaning | Used in |
| --- | --- | --- |
| core | Meets IC2 in regulated development | RQ1 |
| context | EC1 exception | Discussion |

## 9. Screening procedure

Two reviewers screen independently.

### 9.1 Pilot

Both screen 50 records.

## 12. Data extraction form

One row per study.

### 12.1 Metadata

### 12.2 RQ1, activities
"""

MD_PT = """# Protocolo de revisão

**Objetivo**

Mapear o uso de LLMs na certificação de software crítico.

## Questões de investigação

1. QI1: Que atividades são apoiadas?
2. QI2: Como é avaliada a qualidade?

## Critérios de elegibilidade

**Critérios de inclusão:**

- Estudos publicados a partir de 2022
- Estudos que aplicam LLMs a artefactos de certificação
  - inclui casos de segurança gerados por LLM

**Critérios de exclusão:**

- Estudos sem LLM
- Editoriais e prefácios
"""


def _docx(paragraphs, table=None):
    """A minimal .docx: (style, text, list level or None) paragraphs and an optional table."""
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = []
    for style, text, level in paragraphs:
        ppr = ""
        if style:
            ppr += f'<w:pStyle w:val="{style}"/>'
        if level is not None:
            ppr += f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="1"/></w:numPr>'
        body.append(f'<w:p><w:pPr>{ppr}</w:pPr><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>')
    if table:
        rows = "".join("<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in row) + "</w:tr>"
                       for row in table)
        body.append(f"<w:tbl>{rows}</w:tbl>")
    xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document {w}><w:body>{"".join(body)}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml)
    return buf.getvalue()


def _upload(client, name, content, mode=None):
    data = {"file": (io.BytesIO(content if isinstance(content, bytes) else content.encode("utf-8")), name)}
    if mode:
        data["mode"] = mode
    return client.post("/api/protocol/import", data=data, content_type="multipart/form-data")


def test_markdown_with_tables_numbering_and_code(client):
    resp = _upload(client, "protocol.md", MD_TABLES)
    assert resp.status_code == 200, resp.get_json()
    out = resp.get_json()
    f = out["fields"]
    assert f["researchQuestions"].startswith("Objective: The review maps how LLMs support certification work.")
    assert "RQ1: Which activities do LLMs support?" in f["researchQuestions"]
    assert "platform use cases" not in f["researchQuestions"]  # only the question column
    assert "LLM-based system: a system in which an LLM produces content." in f["researchQuestions"]
    assert f["inclusionCriteria"].split("\n")[0].startswith("A study is included when")
    assert "IC2: An LLM-based system produces a certification artefact" in f["inclusionCriteria"]
    assert ("EC1: AI is the object being assured — ML safety cases. Exception: keep continuous assurance processes"
            in f["exclusionCriteria"])
    assert "EC99" not in json.dumps(f)  # fenced code is not protocol text
    assert f["screeningProcess"].startswith("Two reviewers screen independently.")  # the whole section
    assert "Both screen 50 records." in f["screeningProcess"]
    assert f["outcomes"].endswith("Items: Metadata; RQ1, activities")
    assert out["sources"]["exclusionCriteria"] == "8.2 Exclusion criteria, in order of application"
    assert any("IC3, EC2 can only be judged on the full text" in w for w in out["warnings"])
    assert out["missing"] == ["rationale"]
    assert f["screeningTags"] == "core: Meets IC2 in regulated development — RQ1\ncontext: EC1 exception — Discussion"
    # Nothing was saved.
    assert "IC2: An LLM" not in json.dumps(client.get("/api/protocol").get_json())


def test_portuguese_lists_without_codes_get_numbered():
    import app as rsp_app
    fields, sources, warnings = rsp_app._import_extract(rsp_app._import_blocks_markdown(MD_PT))
    assert fields["researchQuestions"].startswith("Objective: Mapear o uso de LLMs")
    assert "QI2: Como é avaliada a qualidade?" in fields["researchQuestions"]
    assert fields["inclusionCriteria"].split("\n") == [
        "IC1: Estudos publicados a partir de 2022",
        "IC2: Estudos que aplicam LLMs a artefactos de certificação; inclui casos de segurança gerados por LLM"]
    assert fields["exclusionCriteria"].split("\n") == ["EC1: Estudos sem LLM", "EC2: Editoriais e prefácios"]
    assert sources["inclusionCriteria"] == "Critérios de inclusão"
    assert any("RSP numbered them IC1–IC2" in w for w in warnings)


def test_plain_text_numbered_headings_and_codes_anywhere():
    import app as rsp_app
    text = ("1 Introduction\nSome background.\n\n2 Method\n"
            "Studies are kept when:\nI1. They use an LLM.\nI2. They are peer reviewed.\n"
            "E1. Not in English.\nE2. Duplicate.\n")
    fields, sources, _ = rsp_app._import_extract(rsp_app._import_blocks_markdown(text))
    assert fields["inclusionCriteria"] == "I1. They use an LLM.\nI2. They are peer reviewed."
    assert fields["exclusionCriteria"] == "E1. Not in English.\nE2. Duplicate."
    assert sources["exclusionCriteria"] == "criteria codes found in the document"


def test_docx_headings_lists_and_tables(client):
    content = _docx([("Heading1", "Research Questions", None), (None, "RQ1: What is supported?", 0),
                     ("Heading1", "Inclusion criteria", None), (None, "Uses an LLM", 0),
                     (None, "except when only mentioned", 1),
                     ("Heading1", "Exclusion criteria", None)],
                    table=[["Code", "Criterion"], ["EC1", "AI is the object"], ["EC2", "Off-domain"]])
    out = _upload(client, "protocol.docx", content).get_json()
    assert out["fields"]["researchQuestions"] == "RQ1: What is supported?"
    assert out["fields"]["inclusionCriteria"] == "IC1: Uses an LLM; except when only mentioned"
    assert out["fields"]["exclusionCriteria"] == "EC1: AI is the object\nEC2: Off-domain"


def test_unreadable_formats_are_refused(client):
    assert _upload(client, "protocol.pdf", b"%PDF-1.4").status_code == 400
    assert _upload(client, "protocol.docx", b"not a zip").status_code == 400
    assert client.post("/api/protocol/import", data={}, content_type="multipart/form-data").status_code == 400


def test_ai_extraction_flags_reworded_text(client, tmp_path, monkeypatch):
    import app as rsp_app
    monkeypatch.setattr(rsp_app, "AI_CONFIG_FILE", str(tmp_path / "ai.json"))
    with open(rsp_app.AI_CONFIG_FILE, "w") as fh:
        json.dump({"enabled": True, "provider": "ollama", "endpoint": "http://localhost:11434", "model": "qwen",
                   "vendor": "ollama", "apiKey": "", "profiles": {}}, fh)
    calls = []

    def fake_chat(cfg, system_prompt, user_prompt, timeout=60, schema=None, think=False, options=None):
        calls.append(options)
        return json.dumps({"inclusionCriteria": "IC1: Written in English",
                           "exclusionCriteria": "EC1: Totally invented wording about quantum bananas"})

    monkeypatch.setattr(rsp_app, "_ai_chat", fake_chat)
    out = _upload(client, "protocol.md", MD_TABLES, mode="ai").get_json()
    assert out["mode"] == "ai" and out["fields"]["inclusionCriteria"] == "IC1: Written in English"
    assert out["aiService"]["local"] is True and calls[0]["num_ctx"] == 32768
    assert any(w.startswith("exclusionCriteria:") for w in out["warnings"])
    assert not any(w.startswith("inclusionCriteria:") for w in out["warnings"])


def test_criteria_catalogue_lists_codes_and_tags(client):
    client.post("/api/protocol", json={
        "inclusionCriteria": "Include when all hold:\nIC1: Written in English\nIC2: An LLM produces a certification artefact",
        "exclusionCriteria": "EC1: AI is the object being assured — ML safety cases. " + "x" * 200 + "\nEC2: Off-domain",
        "screeningTags": "Tag — Meaning\ncore: Meets IC2\ncontext: EC1 exception"})
    c = client.get("/api/protocol/criteria").get_json()
    assert [i["code"] for i in c["inclusion"]] == ["IC1", "IC2"]
    assert [e["code"] for e in c["exclusion"]] == ["EC1", "EC2"]
    assert c["exclusion"][0]["text"].startswith("AI is the object being assured — ML safety cases.")
    assert len(c["exclusion"][0]["short"]) <= 111 and c["exclusion"][0]["short"].endswith("…")
    assert [(t["code"], t["text"]) for t in c["tags"]] == [("core", "Meets IC2"), ("context", "EC1 exception")]
    client.post("/api/protocol", json={})
