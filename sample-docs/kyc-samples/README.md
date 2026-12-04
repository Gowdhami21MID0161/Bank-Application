# KYC sample documents (fictional, for the demo only)

These are **specimen text files** with made-up people and numbers. They are not real identity documents and are
not uploaded to the policy knowledge base (`seed-documents` only reads the top level of `sample-docs/`).

Create the customer profile with **Full name `Ananya Sharma`** and **Date of birth `1992-08-15`**, then submit:

| File | ID type | ID number to type | Expected AI recommendation |
|---|---|---|---|
| `aadhaar-ananya-sharma-SPECIMEN.txt` | AADHAAR | `4987 1234 5679` | **APPROVE** - all checks pass; the admin can approve |
| `pan-ananya-sharma-SPECIMEN.txt` | PAN | `BXKPS4821L` | **APPROVE** |
| `aadhaar-MISMATCH-SPECIMEN.txt` | AADHAAR | `4987 1234 5679` | **REJECT** - the document shows another person's name, date of birth and number; approval is blocked |

Typing a wrong number (for example `1234 5678 9012`) fails the format/checksum check -> **REJECT**.
A JPG/PNG photo cannot be read as text -> **REVIEW** (approval blocked until a readable document is submitted).

## Test KYC with your own name

```
python scripts/make_kyc_specimen.py --name "Your Name" --dob YYYY-MM-DD --type AADHAAR
python scripts/make_kyc_specimen.py --name "Your Name" --dob YYYY-MM-DD --type PAN
```

The name and date of birth must be exactly what your bank profile says. The script writes
`sample-docs/kyc-samples/my-aadhaar-SPECIMEN.txt` (or `my-pan-...`) and prints the ID number to type in the KYC form.
The number is random but passes the format rules (Aadhaar: valid Verhoeff checksum). Use a different name or date of birth
to demo a mismatch. Do not upload real identity documents.
