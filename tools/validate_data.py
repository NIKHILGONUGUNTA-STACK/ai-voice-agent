#!/usr/bin/env python3
"""Independent validation of the generated workbook. Usage: python validate_data.py <pack_dir> [--as-of YYYY-MM-DD]"""
import sys, json, argparse, pandas as pd
ap = argparse.ArgumentParser(); ap.add_argument('pack'); ap.add_argument('--as-of', default='2026-12-10'); ap.add_argument('--customers', type=int, default=100); ap.add_argument('--transactions', type=int, default=1742); a = ap.parse_args()
x = pd.read_excel(f'{a.pack}/data/raw/Inbound_Voice_Agent_Dummy_Data.xlsx', sheet_name=None, dtype=str)
cm = pd.read_excel(f'{a.pack}/data/raw/Inbound_Voice_Agent_Dummy_Data.xlsx', sheet_name='Customer_Master', dtype={'Mobile_Number':str,'Acct1_Number':str,'Acct2_Number':str,'Acct3_Number':str,'Debit_Card_Last4':str,'CC_Last4':str,'Debit_Card_Linked_Account':str})
tx = pd.read_excel(f'{a.pack}/data/raw/Inbound_Voice_Agent_Dummy_Data.xlsx', sheet_name='Last_5_Transactions', dtype={'Account_Number':str})
asof = pd.Timestamp(a.as_of); rates = json.load(open(f'{a.pack}/data/kb/rates.json'))['rows']; res = []
def chk(name, ok, detail=''): res.append((name, bool(ok), detail))
cmap = dict(zip(x['Card_Mapping']['Account_Type'], x['Card_Mapping']['Debit_Card_Type']))
chk('customer count', len(cm) == a.customers, len(cm)); chk('transaction count', len(tx) == a.transactions, len(tx))
for c in ['CIF_ID','Mobile_Number','Acct1_Number']: chk(f'unique {c}', cm[c].is_unique)
accts = pd.concat([cm[[f'Acct{k}_Number', f'Acct{k}_Type', f'Acct{k}_Balance']].set_axis(['n','t','b'], axis=1) for k in (1,2,3)]).dropna(subset=['n'])
chk('account numbers unique', accts['n'].is_unique, len(accts)); chk('mobile format', cm['Mobile_Number'].str.fullmatch(r'[6-9]\d{9}').all())
chk('every txn account exists', tx['Account_Number'].isin(accts['n']).all()); chk('amounts positive', (tx['Amount'] > 0).all()); chk('credit/debit values', tx['Credit_Debit'].isin(['Credit','Debit']).all())
last = tx.sort_values(['Account_Number','Txn_ID']).groupby('Account_Number').tail(1).set_index('Account_Number')['Balance_After']
m = accts.set_index('n')['b']; chk('latest Balance_After equals account balance', (last.reindex(m.index).round(2) == m.round(2)).all())
chk('no negative balances', (tx['Balance_After'] >= 0).all() and (accts['b'] >= 0).all())
# running balance consistency
ok = True
for acc, g in tx.sort_values(['Account_Number','Txn_ID']).groupby('Account_Number'):
    b = g['Balance_After'].tolist(); am = g['Amount'].tolist(); cd = g['Credit_Debit'].tolist()
    for i in range(1, len(g)):
        exp = b[i-1] + am[i] if cd[i] == 'Credit' else b[i-1] - am[i]
        if abs(exp - b[i]) > 0.011: ok = False
chk('running balance consistent per account', ok)
chk('debit card type matches mapping', (cm['Acct1_Type'].map(cmap) == cm['Debit_Card_Type']).all()); chk('card linked to Acct1', (cm['Debit_Card_Linked_Account'] == cm['Acct1_Number']).all())
chk('ECOM/POS/ATM values', all(cm[c].isin(['Enabled','Disabled']).all() for c in ['ECOM_Status','POS_Status','ATM_Status']))
fd = cm.dropna(subset=['FD_Balance']); fr = {(r['tenor_months']): r['value'] for r in rates if r['category'] == 'term_deposit' and r.get('tenor_months') and 'senior' not in r['segment']}
chk('FD rates match rates.json', all(abs(r.FD_Interest_Rate - fr[int(r.FD_Tenor_Months)]) < 1e-9 for r in fd.itertuples())); chk('FD maturity after as-of', (pd.to_datetime(fd['FD_Maturity_Date']) > asof).all())
chk('FD maturity amount formula', all(abs(r.FD_Balance * (1 + r.FD_Interest_Rate / 400) ** (4 * r.FD_Tenor_Months / 12) - r.FD_Maturity_Amount) < 0.011 for r in fd.itertuples()))
ln = cm.dropna(subset=['Loan_Balance']); okl = True
for r in ln.itertuples():
    i = r.Loan_Interest_Rate / 1200; pv = r.EMI_Amount * (1 - (1 + i) ** -r.EMIs_Left) / i
    if abs(pv - r.Loan_Balance) > 0.02 * max(1, 1) + 1: okl = False
chk('loan balance equals PV of remaining EMIs', okl); chk('EMI due on/after as-of', (pd.to_datetime(ln['EMI_Due_Date']) >= asof).all()); chk('EMIs left positive', (ln['EMIs_Left'] > 0).all())
cc = cm.dropna(subset=['CC_Last4']); chk('CC outstanding <= limit', (cc['CC_Outstanding'] <= cc['CC_Limit']).all()); chk('CC due = bill + 20d', ((pd.to_datetime(cc['CC_Due_Date']) - pd.to_datetime(cc['CC_Bill_Date'])).dt.days == 20).all()); chk('CC due on/after as-of', (pd.to_datetime(cc['CC_Due_Date']) >= asof).all())
lines = ['# Validation report', '', f'As-of: {a.as_of}', '', '| Check | Result | Detail |', '|---|---|---|'] + [f'| {n} | {"PASS" if o else "FAIL"} | {d} |' for n, o, d in res]
open(f'{a.pack}/VALIDATION_REPORT.md', 'w').write('\n'.join(lines) + '\n'); print('\n'.join(lines)); sys.exit(0 if all(o for _, o, _ in res) else 1)
