"""Create a FICTIONAL KYC test document (Aadhaar-style or PAN-style) for YOUR profile name and date of birth.

Why: the KYC check compares the uploaded document with the customer profile (ID pattern + checksum, document
keywords, ID number / name / date of birth on the document). To demo it with your own name you need a document
that carries that name - without uploading a real identity document. This script makes a clearly-marked
specimen with a randomly generated number that passes the format rules (Aadhaar: valid Verhoeff checksum).

Usage (from the project folder):
    python scripts/make_kyc_specimen.py --name "Gowdhami J" --dob 2002-05-14 --type AADHAAR
    python scripts/make_kyc_specimen.py --name "Gowdhami J" --dob 2002-05-14 --type PAN
    python scripts/make_kyc_specimen.py --name "Someone Else" --dob 1990-01-01 --type AADHAAR   # -> mismatch demo

Then in the customer site: Profile & KYC -> ID type + the ID number printed below -> upload the generated .txt.
The name and date of birth must be the same as in your profile.
"""
import argparse
import pathlib
import random
import string
from datetime import date

# Verhoeff tables (same algorithm the KYC check uses)
_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
      [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
      [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
      [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
      [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
      [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_check_digit(digits: str) -> str:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return str(_INV[c])


def make_aadhaar() -> str:
    body = str(random.randint(2, 9)) + "".join(random.choice(string.digits) for _ in range(10))
    return body + verhoeff_check_digit(body)


def make_pan(name: str) -> str:
    surname = name.split()[-1].upper()
    initial = surname[0] if surname[0].isalpha() else "X"
    letters = "".join(random.choice(string.ascii_uppercase) for _ in range(3))
    return f"{letters}P{initial}{random.randint(1000, 9999)}{random.choice(string.ascii_uppercase)}"


HEADER = "SPECIMEN - FICTIONAL TEST DOCUMENT FOR THE CAPSTONE DEMO - NOT A REAL IDENTITY DOCUMENT"


def render(id_type: str, name: str, dob: date, number: str) -> str:
    dob_txt = dob.strftime("%d/%m/%Y")
    if id_type == "AADHAAR":
        spaced = " ".join(number[i:i + 4] for i in range(0, 12, 4))
        return f"""{HEADER}

GOVERNMENT OF INDIA
Unique Identification Authority of India (UIDAI)

Aadhaar

{name.upper()}
DOB: {dob_txt}

{spaced}

Aadhaar - Aam Aadmi ka Adhikar
"""
    return f"""{HEADER}

INCOME TAX DEPARTMENT                    GOVT. OF INDIA

Permanent Account Number Card
{number}

Name
{name.upper()}

Date of Birth
{dob_txt}
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True, help="exactly as in your bank profile")
    ap.add_argument("--dob", required=True, help="YYYY-MM-DD, as in your bank profile")
    ap.add_argument("--type", choices=["AADHAAR", "PAN"], default="AADHAAR")
    ap.add_argument("--out", help="output file (default: sample-docs/kyc-samples/my-<type>-SPECIMEN.txt)")
    a = ap.parse_args()

    dob = date.fromisoformat(a.dob)
    number = make_aadhaar() if a.type == "AADHAAR" else make_pan(a.name)
    out = pathlib.Path(a.out or pathlib.Path(__file__).resolve().parent.parent / "sample-docs" / "kyc-samples"
                       / f"my-{a.type.lower()}-SPECIMEN.txt")
    out.write_text(render(a.type, a.name.strip(), dob, number), encoding="utf-8")
    print(f"Created : {out}")
    print(f"ID type : {a.type}")
    print(f"ID number to type in the KYC form: {number}")
    print(f"Profile must say: name = {a.name.strip()}, date of birth = {a.dob}")


if __name__ == "__main__":
    main()
