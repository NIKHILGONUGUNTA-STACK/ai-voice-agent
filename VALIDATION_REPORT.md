# Validation report

As-of: 2026-12-10

| Check | Result | Detail |
|---|---|---|
| customer count | PASS | 100 |
| transaction count | PASS | 1742 |
| unique CIF_ID | PASS |  |
| unique Mobile_Number | PASS |  |
| unique Acct1_Number | PASS |  |
| account numbers unique | PASS | 172 |
| mobile format | PASS |  |
| every txn account exists | PASS |  |
| amounts positive | PASS |  |
| credit/debit values | PASS |  |
| latest Balance_After equals account balance | PASS |  |
| no negative balances | PASS |  |
| running balance consistent per account | PASS |  |
| debit card type matches mapping | PASS |  |
| card linked to Acct1 | PASS |  |
| ECOM/POS/ATM values | PASS |  |
| FD rates match rates.json | PASS |  |
| FD maturity after as-of | PASS |  |
| FD maturity amount formula | PASS |  |
| loan balance equals PV of remaining EMIs | PASS |  |
| EMI due on/after as-of | PASS |  |
| EMIs left positive | PASS |  |
| CC outstanding <= limit | PASS |  |
| CC due = bill + 20d | PASS |  |
| CC due on/after as-of | PASS |  |
