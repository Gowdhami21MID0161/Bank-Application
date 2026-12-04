"""KYC document checks: pattern matching, checksum, keyword matching and profile matching."""
import pytest

from app import kyc

PROFILE = {"full_name": "Ananya Sharma", "date_of_birth": "1992-08-15"}
AADHAAR_DOC = b"""SPECIMEN
Government of India
Unique Identification Authority of India (UIDAI)
AADHAAR
Name: Ananya Sharma
Date of Birth: 15/08/1992
4987 1234 5679
"""
PAN_DOC = b"""INCOME TAX DEPARTMENT   GOVT. OF INDIA
Permanent Account Number Card
BXKPS4821L
Name
ANANYA SHARMA
Date of Birth
15/08/1992
"""
MISMATCH_DOC = b"""Government of India
Unique Identification Authority of India (UIDAI)
AADHAAR
Name: Rohan Verma
Date of Birth: 02/01/1988
5123 4567 8904
"""


def run(id_type, number, content, name="doc.txt", **profile):
    return kyc.run_checks(id_type=id_type, id_number=number, filename=name, content=content, **{**PROFILE, **profile})


def checks(result):
    return {c["name"]: c["passed"] for c in result["checks"]}


def test_verhoeff_checksum():
    assert kyc.verhoeff_valid("498712345679")
    assert not kyc.verhoeff_valid("498712345678")


@pytest.mark.parametrize("id_type,value,ok", [
    ("PAN", "BXKPS4821L", True), ("PAN", "BXKPS4821", False), ("PAN", "1234567890", False),
    ("AADHAAR", "4987 1234 5679", True), ("AADHAAR", "1234 5678 9012", False), ("AADHAAR", "4987 1234 5678", False),
    ("PASSPORT", "K1234567", True), ("PASSPORT", "12345678", False),
    ("VOTER_ID", "ABC1234567", True), ("DRIVING_LICENCE", "KA0120201234567", True),
])
def test_id_format_patterns(id_type, value, ok):
    res = run(id_type, value, b"")
    assert checks(res)["id_format"] is ok


def test_matching_aadhaar_document_is_recommended_for_approval():
    res = run("AADHAAR", "4987 1234 5679", AADHAAR_DOC)
    assert res["recommendation"] == "APPROVE", res["checks"]
    assert all(checks(res).values())
    assert res["id_number_masked"] == "XXXXXXXX5679"  # full number never returned


def test_matching_pan_document_upper_case_name():
    res = run("PAN", "bxkps4821l", PAN_DOC)
    assert res["recommendation"] == "APPROVE", res["checks"]


def test_document_of_another_person_is_rejected():
    res = run("AADHAAR", "4987 1234 5679", MISMATCH_DOC)
    c = checks(res)
    assert res["recommendation"] == "REJECT"
    assert c["id_on_document"] is False and c["name_match"] is False and c["dob_match"] is False
    detail = next(x["detail"] for x in res["checks"] if x["name"] == "id_on_document")
    assert "8904" in detail and "5123" not in detail  # only the last 4 digits of the other number are shown


def test_wrong_document_type_fails_keyword_check():
    res = run("PAN", "BXKPS4821L", AADHAAR_DOC.replace(b"4987 1234 5679", b"BXKPS4821L"))
    assert checks(res)["document_type"] is False
    assert res["recommendation"] != "APPROVE"


def test_name_or_dob_mismatch_blocks_approval():
    assert run("AADHAAR", "4987 1234 5679", AADHAAR_DOC, full_name="Priya Nair")["recommendation"] == "REJECT"
    assert run("AADHAAR", "4987 1234 5679", AADHAAR_DOC, date_of_birth="1990-01-01")["recommendation"] == "REJECT"


def test_unreadable_image_needs_manual_review():
    res = run("AADHAAR", "4987 1234 5679", b"\x89PNG\r\n\x1a\n...", name="photo.png")
    assert res["recommendation"] == "REVIEW"
    assert checks(res)["document_readable"] is False


def test_fallback_summary_never_suggests_approval_on_failure():
    res = run("AADHAAR", "4987 1234 5679", MISMATCH_DOC)
    text = kyc.fallback_summary(res)
    assert text.startswith("Do not approve") and "4987" not in text
