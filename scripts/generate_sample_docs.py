"""Generates the fictional bank policy documents in sample-docs/ (PDF, DOCX and TXT).

Meridian Trust Bank is a FICTIONAL bank; all figures are illustrative training data.
Usage:  pip install reportlab==4.2.5 python-docx==1.1.2 && python scripts/generate_sample_docs.py
The generated files are committed, so this only needs re-running if the content changes.
"""
import pathlib

from docx import Document
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

OUT = pathlib.Path(__file__).resolve().parents[1] / "sample-docs"
BANK = "Meridian Trust Bank (fictional)"

SAVINGS = [
    ("Savings Account Terms and Conditions", [
        f"Document SA-TC-2026 v4.1, effective 1 April 2026. Issued by {BANK}.",
        ("1. Eligibility. A savings account may be opened by any resident individual aged 18 or above, "
         "jointly by up to four individuals, or by a guardian on behalf of a minor. Completion of KYC "
         "(identity proof, address proof and a recent photograph) is mandatory before the account is activated."),
        ("2. Minimum Average Balance. Customers must maintain a Monthly Average Balance (MAB) of INR 10,000 for "
         "accounts in metro and urban branches, INR 5,000 for semi-urban branches and INR 2,500 for rural branches. "
         "Basic Savings Bank Deposit Accounts (BSBDA) have no minimum balance requirement."),
        ("3. Non-maintenance. If the MAB is not maintained, a charge applies as per the Fees and Charges Schedule. "
         "The bank will send an SMS and e-mail alert before levying the charge, and the charge will never make "
         "the balance negative."),
        ("3a. Account variants. Regular Savings is the standard account. Salary Savings accounts opened under an employer tie-up have a zero balance requirement for as long as salary is credited every month; if no salary is credited for three consecutive months the account is converted to Regular Savings. Women's Savings and Senior Citizen Savings follow the Regular Savings balance rules but include a free Platinum debit card."),
        ("3b. Joint accounts. Joint accounts may be operated as 'Either or Survivor', 'Former or Survivor' or 'Jointly'. The mode of operation can be changed only with the written consent of all holders."),
        ('3c. Communication. Account statements are sent by e-mail every month free of charge. A physical passbook is issued on request at the home branch. Transaction alerts are sent by SMS to the registered mobile number only.'),
    ]),
    ("Interest on Savings Deposits", [
        ("4. Interest Rate. Interest is paid at 3.00% per annum on daily balances up to INR 1,00,000 and at 3.50% "
         "per annum on the portion of the daily balance above INR 1,00,000. Rates are reviewed by the bank's "
         "Asset Liability Committee and may change with 30 days' notice."),
        ("5. Calculation and Credit. Interest is calculated on the daily closing balance and credited to the "
         "account quarterly, in the last week of June, September, December and March."),
        ("6. Tax. Interest earned is subject to applicable tax rules. The bank does not deduct TDS on savings "
         "account interest; customers are responsible for declaring it in their returns."),
        ('6a. Sweep-in facility. Customers may link a savings account to a fixed deposit. When the savings balance falls short for a debit, funds are broken from the linked deposit in units of INR 1,000 on a last-in-first-out basis, so the remaining deposit keeps earning the deposit rate.'),
        ('6b. Example. If the daily balance during a quarter is INR 1,50,000, interest is paid at 3.00% on INR 1,00,000 and at 3.50% on INR 50,000 for the days in the quarter, and credited in the last week of the quarter.'),
        ('6c. Deceased depositors. Interest continues to accrue on the account of a deceased depositor until the balance is paid to the nominee or legal heirs.'),
    ]),
    ("Dormant Accounts, Nomination and Closure", [
        ("7. Inoperative Accounts. An account with no customer-induced transaction (deposit, withdrawal, transfer "
         "or cheque) for 24 consecutive months is classified as inoperative (dormant). Interest continues to be "
         "credited. To reactivate, the customer submits a request with fresh KYC documents at any branch or "
         "through video KYC; no reactivation charge is levied."),
        ("8. Nomination. Account holders may nominate one person to receive the balance in the event of death. "
         "Nomination can be registered, changed or cancelled at any time free of charge."),
        ("9. Closure. An account closed within 14 days of opening is closed free of charge. Closure after 14 days "
         "and within 12 months of opening attracts a closure charge of INR 500. There is no closure charge after "
         "12 months."),
        ('10. Unclaimed deposits. Balances in accounts that remain inoperative for 10 years are transferred to the Depositor Education and Awareness Fund as required by regulation. The customer or legal heir can still claim the money, with interest, at any branch.'),
        ("11. Freezing and lien. The bank may freeze or mark a lien on the account only on the order of a court, a tax authority or a law-enforcement agency, or with the customer's written consent for a loan. The customer is informed by SMS and e-mail within one working day."),
        ('12. Changes to these terms. Any change to charges or terms is notified at least 30 days in advance on the website, by e-mail and in branches. Customers who do not accept a change may close the account within 60 days without any closure charge.'),
    ]),
]

FEES = [
    ("Schedule of Fees and Charges - Retail Banking", [
        f"Schedule FC-2026-Q4, effective 1 October 2026. Issued by {BANK}. All charges are exclusive of GST at 18%.",
        ("A. Account maintenance. Non-maintenance of Monthly Average Balance: INR 600 per quarter for metro and "
         "urban branches, INR 300 per quarter for semi-urban branches and INR 150 per quarter for rural branches."),
        ("B. Duplicate statement: INR 100 per statement. Balance certificate: INR 150. Interest certificate: free "
         "once per financial year, INR 100 thereafter."),
        ("C. Cheque book: 25 cheque leaves free per financial year; thereafter INR 4 per leaf. Stop payment of a "
         "cheque: INR 100 per instruction. Cheque return for insufficient funds: INR 500 per instance."),
        ('C2. Demand drafts: INR 50 for amounts up to INR 10,000; INR 4 per INR 1,000 above INR 10,000, subject to a maximum of INR 10,000. Cancellation of a demand draft: INR 100. Duplicate demand draft: INR 150.'),
        ('C3. Standing instructions: setting up a standing instruction is free; each standing instruction that fails due to insufficient funds costs INR 100. Signature verification or photo attestation: INR 100 per request.'),
        ('C4. Charges are debited at the end of the month in which the service is used, except quarterly charges, which are debited in the first week of the following quarter. Waivers apply to Basic Savings Bank Deposit Accounts and to senior citizens for items B and C.'),
    ]),
    ("Cards and ATM Charges", [
        ("D. Debit card annual fee: INR 250 for the Classic card and INR 750 for the Platinum card, charged on the "
         "card anniversary. Replacement of a lost or damaged card: INR 200."),
        ("E. ATM usage: the first 5 transactions per month at Meridian Trust Bank ATMs are free (financial and "
         "non-financial combined). Each additional transaction costs INR 21. At other banks' ATMs, 3 transactions "
         "per month are free in metro locations and 5 in non-metro locations; thereafter INR 21 per transaction."),
        ("F. Card transactions in foreign currency carry a currency conversion markup of 3.5% of the transaction "
         "amount. Declined transactions at other banks' ATMs due to insufficient balance cost INR 25."),
        ('F2. Daily limits: Classic debit card cash withdrawal limit INR 40,000 per day and purchase limit INR 1,00,000 per day; Platinum card cash withdrawal limit INR 1,00,000 per day and purchase limit INR 3,00,000 per day. Customers can lower these limits at any time in the mobile app.'),
        ('F3. PIN regeneration through the app or ATM is free; PIN regeneration requested at a branch costs INR 50. International usage must be enabled in the app before the card is used abroad.'),
        ('F4. Cash withdrawal at merchant locations (cash at point of sale) is free up to INR 2,000 per day in tier 3 to 6 centres and is not offered elsewhere.'),
    ]),
    ("Fund Transfer and Cash Charges", [
        ("G. NEFT and RTGS transfers made through internet or mobile banking are free. NEFT at a branch costs "
         "INR 2.50 for amounts up to INR 10,000 and INR 5 above INR 10,000. RTGS at a branch costs INR 20 for "
         "amounts from INR 2 lakh to INR 5 lakh and INR 45 above INR 5 lakh."),
        ("H. IMPS: free up to INR 1,000; INR 5 per transfer above INR 1,000 and up to INR 1 lakh; INR 15 per "
         "transfer above INR 1 lakh and up to the IMPS limit of INR 5 lakh. UPI transfers are free."),
        ("I. Cash deposit at branch: 4 cash transactions per month free; thereafter INR 50 per transaction. "
         "SMS alerts: INR 15 per quarter."),
        ('J. Cash handling: cash deposits above INR 2 lakh in a single day require the PAN of the depositor. Coin exchange and soiled note exchange at branches are free.'),
        ("K. Locker and other services are covered by separate schedules. Charges for services not listed in this schedule are available on request at any branch and on the bank's website."),
        ('L. Reversal of wrongly levied charges. If a charge was levied in error, it is reversed within 7 working days of the customer reporting it, without the customer having to visit a branch.'),
    ]),
]

LOANS = [
    ("Loan Eligibility Policy - Personal and Home Loans", [
        f"Policy LN-EL-2026 v2.3, approved by the Credit Committee on 15 August 2026. Issued by {BANK}.",
        "1. Purpose. This policy sets the minimum eligibility criteria for unsecured personal loans and secured "
        "home loans. Meeting these criteria does not guarantee approval; every application is assessed by an "
        "authorised credit officer.",
        "2. Personal loan - applicant criteria. Age between 21 and 60 years at loan maturity. Salaried applicants "
        "must have a minimum net monthly income of INR 25,000 and at least 1 year with the current employer; "
        "self-employed applicants need 3 years of business continuity and ITRs for 2 years.",
        "3. Personal loan - credit criteria. A minimum CIBIL (credit bureau) score of 700 is required. The total "
        "of all EMIs including the proposed loan must not exceed 50% of net monthly income (FOIR limit).",
        "4. Personal loan - amount and tenure. Loan amount from INR 50,000 to INR 25 lakh. Tenure from 12 to 60 "
        "months. Processing fee: 1.5% of the loan amount, subject to a maximum of INR 10,000.",
        "4a. Documents. Identity and address proof, the last 3 months' salary slips, 6 months' bank statements and Form 16 for salaried applicants; for self-employed applicants, 2 years' ITRs, audited financials and 12 months' bank statements.",
        "4b. Interest rate. Personal loans carry a fixed rate linked to the applicant's credit score and income band, disclosed in the sanction letter before acceptance.",
        '4c. Decision timelines. A decision on a complete personal-loan application is communicated within 3 working days. Reasons for rejection are given in writing on request.',
        '4d. Co-applicants. A spouse or parent with income may join as co-applicant; their income is added for the FOIR calculation and both become jointly liable for repayment.',
    ]),
    ("Home Loans and Prepayment", [
        "5. Home loan - tenure and age. Maximum tenure is 30 years, and the loan must be repaid before the "
        "borrower turns 70.",
        "6. Home loan - Loan-to-Value (LTV). Up to 90% of property value for loans up to INR 30 lakh; up to 80% "
        "for loans above INR 30 lakh and up to INR 75 lakh; up to 75% for loans above INR 75 lakh.",
        "7. Home loan - processing fee: 0.50% of the loan amount, maximum INR 15,000.",
        "8. Prepayment and foreclosure. No prepayment or foreclosure charge applies to floating-rate loans taken "
        "by individuals. For fixed-rate personal loans, a foreclosure charge of 3% of the outstanding principal "
        "applies if closed within 12 months, and 2% thereafter.",
        "9. Home loan - eligible properties. Loans are granted for purchase of a ready or under-construction residential property, construction on an owned plot, and extension or repair. The property must have a clear, marketable title verified by the bank's empanelled lawyer.",
        "10. Home loan - disbursement. For under-construction properties the loan is disbursed in stages linked to construction progress certified by the bank's valuer. Pre-EMI interest is charged on the amount disbursed.",
        '11. Insurance. Property insurance against fire and natural calamities is mandatory for home loans. Life cover for the borrower is optional and is never a condition for sanction.',
        '12. Missed EMIs. A penal charge of 2% per annum on the overdue amount applies to missed EMIs. Accounts with EMIs overdue for more than 90 days are classified as non-performing.',
    ]),
]

DISPUTE_PAGES = [
    f"""CARD DISPUTE AND UNAUTHORISED TRANSACTION PROCEDURE
Procedure CD-PR-2026 v3.0, effective 1 July 2026. Issued by {BANK}.

1. Scope
This procedure applies to debit card and credit card transactions that a customer does not recognise, did not authorise, or where goods or services were not received.

2. Blocking the card immediately
If a card is lost, stolen or used without authorisation, the customer must block it immediately through the mobile banking app (Cards > Block card), internet banking, or the 24x7 phone banking helpline printed on the back of the card. Blocking is free of charge and takes effect instantly.

3. Raising a dispute
A dispute must be raised within 30 days of the transaction statement date using the online dispute form or at any branch. The customer receives a dispute reference number by SMS and e-mail.
""",
    """4. Customer liability for unauthorised electronic transactions
Zero liability: if the customer reports the unauthorised transaction within 3 working days of receiving the bank's alert, the customer bears no loss.
Limited liability: if reported within 4 to 7 working days, the customer's liability is limited to the transaction value or INR 10,000 for basic savings accounts and INR 25,000 for other savings accounts and credit cards with a limit up to INR 5 lakh, whichever is lower.
Beyond 7 working days, liability is decided as per the bank's Board-approved policy.

5. Shadow credit and timelines
For eligible disputes the bank credits the disputed amount to the account (shadow credit) within 10 working days of the report. The dispute is resolved and the customer's liability established within 90 days of the report. If the dispute is decided against the customer, the shadow credit is reversed after 7 days' notice.

6. Escalation
If the customer is not satisfied with the outcome, they may escalate to the Principal Nodal Officer, and after 30 days to the Banking Ombudsman.
""",
]

PRIVACY = [
    ("Customer Privacy Policy", [
        f"Policy PR-PP-2026 v5.0, effective 1 January 2026. Issued by {BANK}.",
        ("1. Data we collect. Identity and KYC information (name, date of birth, address, identity document "
         "numbers), contact details, account and transaction data, device and login information for online "
         "banking, and call recordings with customer service."),
        ("2. Purpose of use. To open and operate accounts, process transactions, meet legal and regulatory "
         "obligations (including KYC and anti-money laundering), prevent fraud, and - only with the customer's "
         "consent - to send marketing communication."),
        ("3. We never sell personal data. Data is shared only with credit bureaus, regulators and law "
         "enforcement as required by law, and with service providers bound by confidentiality contracts."),
        ('3a. Cookies and digital channels. The website and app use essential cookies for security and session management. Analytics cookies are used only with consent and can be switched off in the privacy settings of the app.'),
        ('3b. Cross-border transfer. Customer data is stored in data centres located in India. Data is transferred abroad only where required to process an international transaction initiated by the customer, such as a SWIFT payment.'),
        ("3c. Children. Data of minors is processed only with the consent of the guardian who opened the account, and is used only to operate the minor's account."),
    ]),
    ("Retention, Rights and Grievances", [
        ("4. Retention. Customer records and transaction data are retained for 8 years after the account is "
         "closed or the business relationship ends, as required by anti-money-laundering regulations, and "
         "securely deleted thereafter."),
        ("5. Customer rights. Customers can request access to their data, correction of inaccurate data, and "
         "withdrawal of marketing consent at any time through internet banking or any branch. Requests are "
         "completed within 30 days."),
        ("6. Security. Data is encrypted in transit and at rest. Staff access is role-based and logged. The bank "
         "will never ask for a PIN, password or OTP by phone, SMS or e-mail."),
        ("7. Grievance Officer. Privacy complaints are handled by the Grievance Officer, who acknowledges a "
         "complaint within 48 hours and resolves it within 30 days."),
        ('8. Data breaches. If a personal-data breach is likely to affect customers, the bank informs affected customers and the relevant authority without undue delay, explains the likely impact and the steps being taken, and offers support such as card reissue at no charge.'),
        ('9. Automated decisions. Where an automated system contributes to a decision such as fraud screening, a customer may ask for a human review of the decision through any branch or the Grievance Officer.'),
        ('10. Updates to this policy. The bank reviews this policy every year. Material changes are notified to customers by e-mail at least 30 days before they take effect.'),
    ]),
]

FIXED_DEPOSIT_DEMO = [
    """FIXED DEPOSIT POLICY - PREMATURE WITHDRAWAL AND SENIOR CITIZEN BENEFITS
Policy FD-PW-2026 v1.0, effective 1 December 2026. Issued by Meridian Trust Bank (fictional).

1. Product
Fixed deposits (FD) can be opened for a minimum of INR 5,000 and for tenures from 7 days to 10 years. Interest can be paid out monthly, quarterly or reinvested (cumulative option).

2. Senior citizens
Resident senior citizens (aged 60 and above) receive an additional 0.50% per annum over the card rate on deposits of all tenures. Super senior citizens (aged 80 and above) receive an additional 0.75% per annum.
""",
    """3. Premature withdrawal
A fixed deposit may be withdrawn before maturity. A penalty of 1.00% is applied: interest is paid at the rate applicable for the period the deposit actually remained with the bank, minus 1.00%. No penalty applies to deposits withdrawn after 12 months for the purpose of medical treatment, on submission of a hospital bill.
Deposits closed within 7 days of opening earn no interest.

4. Loan against FD
Customers may take an overdraft of up to 90% of the FD principal at 1.00% above the FD rate, instead of breaking the deposit.

5. Auto-renewal
Unless instructed otherwise, an FD is automatically renewed on maturity for the same tenure at the rate prevailing on the renewal date.
""",
]


def make_pdf(path: pathlib.Path, sections):
    styles = getSampleStyleSheet()
    story = []
    for i, (heading, paras) in enumerate(sections):
        if i:
            story.append(PageBreak())
        story.append(Paragraph(heading, styles["Heading1"]))
        story.append(Spacer(1, 8))
        for p in paras:
            story.append(Paragraph(p, styles["BodyText"]))
            story.append(Spacer(1, 6))
    SimpleDocTemplate(str(path), pagesize=A4, title=sections[0][0], author=BANK).build(story)


def make_docx(path: pathlib.Path, sections):
    doc = Document()
    for i, (heading, paras) in enumerate(sections):
        if i:
            doc.add_page_break()
        doc.add_heading(heading, level=1)
        for p in paras:
            doc.add_paragraph(p)
    doc.core_properties.title = sections[0][0]
    doc.save(str(path))


def main():
    OUT.mkdir(exist_ok=True)
    (OUT / "demo").mkdir(exist_ok=True)
    make_pdf(OUT / "savings-account-terms.pdf", SAVINGS)
    make_pdf(OUT / "fees-and-charges-schedule.pdf", FEES)
    make_docx(OUT / "loan-eligibility-policy.docx", LOANS)
    (OUT / "card-dispute-procedure.txt").write_bytes("\f".join(DISPUTE_PAGES).encode("utf-8"))
    make_pdf(OUT / "privacy-policy.pdf", PRIVACY)
    # NOT seeded: uploaded live during the demo (step 5) to prove upload -> Blob -> ingestion -> answer
    (OUT / "demo" / "fixed-deposit-policy.txt").write_bytes("\f".join(FIXED_DEPOSIT_DEMO).encode("utf-8"))
    for p in sorted(OUT.rglob("*.*")):
        print(f"{p.relative_to(OUT)}  {p.stat().st_size} bytes")


if __name__ == "__main__":
    main()
