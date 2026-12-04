from app import prompts
from app.ingestion import build_chunks, chunk_page, count_tokens, extract_pages
from app.rag import PolicyAnswer, Retrieved, _parse, ground_sources

LONG = "\n\n".join(
    f"Clause {i}. The bank charges INR {i * 10} for service number {i}. This applies to all savings accounts "
    f"opened after 1 April 2024 and is reviewed every quarter by the pricing committee." for i in range(1, 60))


# ---------------------------------------------------------------- chunking
def test_chunks_respect_size_and_overlap():
    chunks = chunk_page(LONG, size=200, overlap=60)
    assert len(chunks) > 5
    assert all(count_tokens(c) <= 200 for c in chunks)
    # overlap: the last clause of chunk n reappears at the start of chunk n+1
    for a, b in zip(chunks, chunks[1:]):
        assert a.splitlines()[-1] in b


def test_bigger_chunks_mean_fewer_chunks():
    assert len(chunk_page(LONG, 600, 60)) < len(chunk_page(LONG, 300, 50))


def test_txt_form_feed_marks_pages():
    pages = extract_pages("terms.txt", "Page one text.\fPage two text.".encode())
    assert pages == [(1, "Page one text."), (2, "Page two text.")]


def test_chunk_ids_are_deterministic_and_metadata_complete():
    data = LONG.encode()
    a, pages = build_chunks("fees.txt", "bank-policies/fees.txt", "abc123", "2026-12-04", data, 300, 50)
    b, _ = build_chunks("fees.txt", "bank-policies/fees.txt", "abc123", "2026-12-04", data, 300, 50)
    assert [c.id for c in a] == [c.id for c in b]  # re-ingesting the same blob never duplicates
    c, _ = build_chunks("fees.txt", "bank-policies/fees.txt", "changed", "2026-12-04", data, 300, 50)
    assert {x.id for x in a}.isdisjoint({x.id for x in c})  # changed content -> new ids (old ones deleted)
    meta = a[0].payload
    for key in ("document_name", "blob_path", "page", "chunk_id", "upload_date", "chunk_index", "sha256"):
        assert key in meta


# ---------------------------------------------------------------- structured output validation
def test_parse_valid_json():
    p = _parse('{"answer": "INR 21 per transaction", "sources": [{"document": "fees.pdf", "page": 2}], '
               '"confidence": 0.9, "found": true}')
    assert isinstance(p, PolicyAnswer) and p.sources[0].page == 2


def test_parse_fenced_and_word_confidence():
    p = _parse('```json\n{"answer": "x", "sources": [], "confidence": "high", "found": true}\n```')
    assert p and p.confidence == 0.9


def test_parse_rejects_invalid():
    assert _parse("The fee is INR 21.") is None
    assert _parse('{"answer": "x", "confidence": 7}') is None   # out of range
    assert _parse('{"sources": []}') is None                    # missing answer


def _r(doc, page, score=0.6):
    return Retrieved("t", doc, page, f"bank-policies/{doc}", f"id-{doc}-{page}", score, 50)


def test_grounding_drops_citations_not_in_context():
    parsed = PolicyAnswer(answer="x", sources=[{"document": "invented.pdf", "page": 1}], confidence=0.9)
    assert ground_sources(parsed, [_r("fees.pdf", 2)]) == []


def test_grounding_keeps_and_normalises_valid_citations():
    parsed = PolicyAnswer(answer="x", sources=[{"document": "FEES.pdf", "page": 9}, {"document": "fees.pdf", "page": 2}],
                          confidence=0.9)
    out = ground_sources(parsed, [_r("fees.pdf", 2, 0.7), _r("fees.pdf", 3, 0.5)])
    assert out == [{"document": "fees.pdf", "page": 2, "blob_path": "bank-policies/fees.pdf",
                    "chunk_id": "id-fees.pdf-2", "score": 0.7}]


# ---------------------------------------------------------------- prompt assets
def test_prompt_templates_are_versioned_and_complete():
    v3 = prompts.load("policy_qa", "v3")
    assert v3.semver == "3.1.0" and v3.json_mode and len(v3.few_shot) >= 2
    system = v3.system.lower()
    for must in ("role", "tone", "scope", "refusal", "only from the provided context"):
        assert must in system
    msgs = v3.render(context="CTX", question="Q?")
    assert msgs[0]["role"] == "system" and "CTX" in msgs[-1]["content"] and "{{" not in msgs[-1]["content"]
    tools = prompts.load("transaction_explain", "v1").tools
    assert {t["function"]["name"] for t in tools} == {"list_my_accounts", "get_recent_transactions"}
