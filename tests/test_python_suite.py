#!/usr/bin/env python3
"""Comprehensive stdlib unit & integration test suite for MyNetWorth."""

from __future__ import annotations

import base64
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from urllib.parse import parse_qs, urlparse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from py.builder import build_html  # noqa: E402
from py.fidelity_parser import (  # noqa: E402
    detect_file_kind,
    merge_parsed_into_vault,
    parse_activity_csv,
    parse_balances_csv,
    parse_fidelity_file,
    parse_positions_csv,
    parse_statement_text,
)
from py.server import create_server  # noqa: E402
from py.snaptrade_client import (  # noqa: E402
    compute_snaptrade_signature,
    normalize_institution_name,
    repair_snaptrade_vault_anomalies,
)
from py.state_schema import classify_account_type, classify_asset_class, empty_vault  # noqa: E402
from py.watcher import FidelityFolderWatcher, is_candidate_file  # noqa: E402

SAMPLE_POSITIONS_CSV = """\ufeffAccount Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar,Today's Gain/Loss Percent,Total Gain/Loss Dollar,Total Gain/Loss Percent,Percent Of Account,Cost Basis Total,Average Cost Basis,Type
Z12345678,Individual - TOD,VOO,VANGUARD S&P 500 ETF,100,$550.00,+$3.50,"$55,000.00",+$350.00,+0.64%,"$12,000.00",+27.91%,73.33%,"$43,000.00",$430.00,Cash
Z12345678,Individual - TOD,SPAXX**,FIDELITY GOVERNMENT MONEY MARKET,,,--,"$15,000.00",--,--,--,--,20.00%,--,--,Cash
Z12345678,Individual - TOD,Pending Activity,Pending Activity,,,--,"$5,000.00",--,--,--,--,6.67%,--,--,Cash
234567890,Roth IRA,NVDA,NVIDIA CORP,200,$150.00,-$2.00,"$30,000.00",-$400.00,-1.32%,"$10,000.00",+50.00%,100.00%,"$20,000.00",$100.00,Cash

"The data and information in this spreadsheet is provided to you solely for your use."
"Date downloaded Dec-21-2026 4:15 p.m ET"
"""

SAMPLE_ACTIVITY_CSV = """

Run Date,Account,Account Number,Action,Symbol,Description,Type,Quantity,Price ($),Commission ($),Fees ($),Accrued Interest ($),Amount ($),Cash Balance ($),Settlement Date
01/15/2026,Individual - TOD,Z12345678,ELECTRONIC FUNDS TRANSFER RECEIVED,,,,0,0,0,0,0,5000.00,5000.00,01/15/2026
01/16/2026,Individual - TOD,Z12345678,YOU BOUGHT FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash),SPAXX,FIDELITY GOVERNMENT MONEY MARKET,Cash,5000,1.00,0,0,0,-5000.00,0.00,01/16/2026
02/03/2026,Individual - TOD,Z12345678,YOU BOUGHT NVIDIA CORP (NVDA) (Cash),NVDA,NVIDIA CORP,Cash,20,120.00,0,0,0,-2400.00,2600.00,02/04/2026
02/03/2026,Individual - TOD,Z12345678,YOU BOUGHT NVIDIA CORP (NVDA) (Cash),NVDA,NVIDIA CORP,Cash,20,120.00,0,0,0,-2400.00,200.00,02/04/2026
04/10/2026,Individual - TOD,Z12345678,YOU SOLD NVIDIA CORP (NVDA) (Cash),NVDA,NVIDIA CORP,Cash,-40,145.00,0,0.16,0,5799.84,5999.84,04/11/2026
06/28/2026,Individual - TOD,Z12345678,DIVIDEND RECEIVED VANGUARD S&P 500 ETF (VOO),VOO,VANGUARD S&P 500 ETF,Cash,0,0,0,0,0,215.50,6215.34,06/28/2026
06/30/2026,Roth IRA,234567890,CONTRIBUTION CURRENT YEAR,,,,0,0,0,0,0,7000.00,7000.00,06/30/2026
07/12/2026,Individual - TOD,Z12345678,ELECTRONIC FUNDS TRANSFER PAID,,,,0,0,0,0,0,-1000.00,5215.34,07/12/2026

"The data and information in this spreadsheet is provided solely for informational purposes."
"""

SAMPLE_STATEMENT_TEXT = """
Fidelity Investments
INVESTMENT REPORT
November 1, 2026 - November 30, 2026

Account Summary
Account Name                 Account Number   Beginning Value   Additions   Subtractions   Change in Investment Value   Ending Value
Individual - TOD             Z12-345678       $70,000.00        $2,000.00   ($500.00)      $3,500.00                    $75,000.00
Roth IRA                     234-567890       $28,000.00        $500.00     $0.00          $1,500.00                    $30,000.00
Total                                         $98,000.00        $2,500.00   ($500.00)      $5,000.00                    $105,000.00

Income Summary
Taxable Dividends            $182.40
Taxable Interest             $64.10
Net Realized Gain/Loss       $1,240.00
"""


class FidelityParserTests(unittest.TestCase):
  def test_account_and_asset_classifiers(self) -> None:
    self.assertEqual(classify_account_type("Roth IRA", "234"), ("Roth IRA", "tax_free"))
    self.assertEqual(classify_account_type("Employer 401(k)", "884"), ("401(k)", "tax_deferred"))
    self.assertEqual(classify_account_type("Health Savings Account", "241"), ("HSA", "hsa"))
    self.assertEqual(classify_account_type("Cash Management", "Z99"), ("Cash Management", "cash"))
    self.assertEqual(classify_account_type("Individual - TOD", "Z12"), ("Individual Brokerage", "taxable"))

    self.assertEqual(classify_asset_class("SPAXX**", "FIDELITY GOVERNMENT MONEY MARKET"), "Cash & Core")
    self.assertEqual(classify_asset_class("VOO", "VANGUARD S&P 500 ETF"), "US Index & ETFs")
    self.assertEqual(classify_asset_class("FXNAX", "FIDELITY US BOND INDEX"), "Fixed Income")
    self.assertEqual(classify_asset_class("VXUS", "VANGUARD TOTAL INTL"), "International Equity")
    self.assertEqual(classify_asset_class("FBTC", "FIDELITY WISE ORIGIN BITCOIN"), "Crypto & Digital")
    self.assertEqual(classify_asset_class("NVDA", "NVIDIA CORP"), "US Equities")

  def test_positions_csv_parsing_and_core_cash(self) -> None:
    self.assertEqual(detect_file_kind("Portfolio_Positions_Dec-21-2026.csv", SAMPLE_POSITIONS_CSV.encode("utf-8")), "positions_csv")
    parsed = parse_positions_csv(SAMPLE_POSITIONS_CSV, "Portfolio_Positions_Dec-21-2026.csv")
    self.assertEqual(parsed["asOf"], "2026-12-21")
    self.assertEqual(len(parsed["accounts"]), 2)
    self.assertEqual(len(parsed["positions"]), 4)
    self.assertAlmostEqual(parsed["accounts"]["Z12345678"]["currentValue"], 75000.00)
    self.assertAlmostEqual(parsed["accounts"]["Z12345678"]["cashValue"], 20000.00)  # SPAXX + Pending
    self.assertAlmostEqual(parsed["accounts"]["Z12345678"]["investedValue"], 55000.00)
    self.assertAlmostEqual(parsed["accounts"]["234567890"]["currentValue"], 30000.00)
    spaxx = next(p for p in parsed["positions"] if p["symbol"] == "SPAXX")
    self.assertTrue(spaxx["isCoreCash"])
    self.assertEqual(spaxx["assetClass"], "Cash & Core")

  def test_activity_csv_dedup_and_identical_same_day_fills(self) -> None:
    parsed = parse_activity_csv(SAMPLE_ACTIVITY_CSV, "Accounts_History.csv")
    self.assertEqual(len(parsed["transactions"]), 8)
    # Two identical same-day NVDA fills must have distinct IDs!
    nvda_buys = [t for t in parsed["transactions"] if t["symbol"] == "NVDA" and t["category"] == "trade_buy"]
    self.assertEqual(len(nvda_buys), 2)
    self.assertNotEqual(nvda_buys[0]["id"], nvda_buys[1]["id"])
    # SPAXX auto-sweep tagged isSweep=True
    sweeps = [t for t in parsed["transactions"] if t["isSweep"]]
    self.assertEqual(len(sweeps), 1)
    self.assertEqual(sweeps[0]["category"], "sweep_buy")

    # Re-importing the exact same CSV into vault must deduplicate 100% cleanly!
    vault = empty_vault()
    r1 = merge_parsed_into_vault(vault, parsed)
    self.assertEqual(r1["added"], 8)
    self.assertEqual(r1["skippedDup"], 0)

    r2 = merge_parsed_into_vault(vault, parsed)
    self.assertEqual(r2["added"], 0)
    self.assertEqual(r2["skippedDup"], 8)
    self.assertEqual(len(vault["transactions"]), 8)

  def test_balances_csv(self) -> None:
    raw = "Date,Account Number,Account Name,Ending Balance\n2026-10-31,Z12345678,Individual - TOD,$70000.00\n2026-11-30,Z12345678,Individual - TOD,$75000.00\n"
    self.assertEqual(detect_file_kind("Account_Balances.csv", raw.encode()), "balances_csv")
    parsed = parse_balances_csv(raw, "Account_Balances.csv")
    self.assertEqual(len(parsed["balanceHistory"]), 2)
    self.assertEqual(parsed["balanceHistory"][1]["balance"], 75000.0)

  def test_statement_text_parser(self) -> None:
    parsed = parse_statement_text(SAMPLE_STATEMENT_TEXT, filename="Statement11302026.pdf", page_count=12)
    st = parsed["statement"]
    self.assertEqual(st["periodStart"], "2026-11-01")
    self.assertEqual(st["periodEnd"], "2026-11-30")
    self.assertEqual(len(st["accounts"]), 2)
    self.assertAlmostEqual(st["beginningValue"], 98000.00)
    self.assertAlmostEqual(st["endingValue"], 105000.00)
    self.assertAlmostEqual(st["additions"], 2500.00)
    self.assertAlmostEqual(st["withdrawals"], -500.00)
    self.assertAlmostEqual(st["dividends"], 182.40)
    self.assertAlmostEqual(st["interest"], 64.10)
    self.assertEqual(len(parsed["balanceHistory"]), 2)

    # Linking test: Fidelity Statement PDF account numbers (Z12-345678 / 234-567890)
    # must merge directly onto existing SnapTrade Fidelity accounts by Last-4 without duplicates!
    vault = empty_vault()
    vault["accounts"] = {
        "ST_FID_IND": {"id": "ST_FID_IND", "snapTradeId": "u1", "maskedNumber": "****5678", "name": "INDIVIDUAL TRADING", "type": "Individual Brokerage", "taxBucket": "taxable", "institution": "Fidelity", "currentValue": 80000.0, "asOf": "2026-12-21"},
        "ST_FID_ROTH": {"id": "ST_FID_ROTH", "snapTradeId": "u2", "maskedNumber": "****7890", "name": "ROTH IRA", "type": "Roth IRA", "taxBucket": "tax_free", "institution": "Fidelity", "currentValue": 32000.0, "asOf": "2026-12-21"},
    }
    summary = merge_parsed_into_vault(vault, parsed)
    self.assertEqual(summary["accountsLinked"], 2)
    self.assertEqual(len(vault["accounts"]), 2)  # Zero duplicates created!
    bh_aids = {pt["accountId"] for pt in vault["balanceHistory"]}
    self.assertEqual(bh_aids, {"ST_FID_IND", "ST_FID_ROTH"})
    stmt_aids = {sa["accountId"] for sa in vault["statements"][0]["accounts"]}
    self.assertEqual(stmt_aids, {"ST_FID_IND", "ST_FID_ROTH"})

  def test_demo_data_auto_replaced_on_first_real_import(self) -> None:
    vault = empty_vault()
    vault["isDemo"] = True
    vault["accounts"]["DEMO"] = {"id": "DEMO", "name": "Demo Account"}
    parsed = parse_fidelity_file("Portfolio_Positions_Dec-21-2026.csv", SAMPLE_POSITIONS_CSV.encode("utf-8"))
    summary = merge_parsed_into_vault(vault, parsed)
    self.assertTrue(summary["clearedDemo"])
    self.assertFalse(vault["isDemo"])
    self.assertNotIn("DEMO", vault["accounts"])
    self.assertIn("Z12345678", vault["accounts"])

  def test_empower_transactions_csv_and_dedup(self) -> None:
    emp_csv = (
        "Date,Account,Description,Category,Tags,Amount\n"
        "2018-01-15,Chase Checking,Direct Deposit Employer,Paychecks/Salary,,4500.00\n"
        "2018-02-01,Chase Sapphire Reserve,Whole Foods Market,Groceries,food,-142.35\n"
        "2019-06-28,Fidelity Individual - TOD,Vanguard S&P 500 (VOO) Div,Dividends,,312.40\n"
        "2020-03-15,Fidelity Roth IRA,Buy VOO (VOO),Securities Trades,,-2000.00\n"
        "2023-07-01,Ally High Yield Savings,Monthly Interest,Interest,,85.10\n"
        "2026-11-10,Chase Sapphire Reserve,Payment Thank You,Credit Card Payments,,1500.00\n"
    )
    self.assertEqual(detect_file_kind("Empower_Transactions_2018-2026.csv", emp_csv.encode("utf-8")), "empower_transactions_csv")
    parsed = parse_fidelity_file("Empower_Transactions_2018-2026.csv", emp_csv.encode("utf-8"))
    self.assertEqual(parsed["kind"], "empower_transactions_csv")
    self.assertEqual(len(parsed["transactions"]), 6)
    self.assertEqual(len(parsed["accounts"]), 5)
    cats = {t["description"]: t["category"] for t in parsed["transactions"]}
    self.assertEqual(cats["Direct Deposit Employer"], "contribution")
    self.assertEqual(cats["Whole Foods Market"], "withdrawal")
    self.assertEqual(cats["Vanguard S&P 500 (VOO) Div"], "dividend")
    self.assertEqual(cats["Monthly Interest"], "interest")
    self.assertEqual(cats["Payment Thank You"], "transfer_in")

    # Credit card classified under liability bucket, savings under cash
    buckets = {a["name"]: a["taxBucket"] for a in parsed["accounts"].values()}
    self.assertEqual(buckets["Chase Sapphire Reserve"], "liability")
    self.assertEqual(buckets["Ally High Yield Savings"], "cash")
    self.assertEqual(buckets["Fidelity Roth IRA"], "tax_free")

    # Deduplication on re-import
    vault = empty_vault()
    r1 = merge_parsed_into_vault(vault, parsed)
    self.assertEqual(r1["added"], 6)
    r2 = merge_parsed_into_vault(vault, parsed)
    self.assertEqual(r2["added"], 0)
    self.assertEqual(r2["skippedDup"], 6)

  def test_empower_wide_networth_csv_2018_to_2026_with_liabilities(self) -> None:
    wide_csv = (
        "Date,Cash,Investments,Credit,Mortgage,Assets,Liabilities,Net Worth\n"
        "2018-01-31,$15000,$120000,$2500,$300000,$135000,$302500,-$167500\n"
        "2022-06-30,$32000,$410000,$3000,$265000,$442000,$268000,$174000\n"
        "2026-12-21,$55000,$980000,$4000,$220000,$1035000,$224000,$811000\n"
    )
    self.assertEqual(detect_file_kind("Empower_NetWorth_2018_2026.csv", wide_csv.encode("utf-8")), "empower_balances_wide_csv")
    parsed = parse_fidelity_file("Empower_NetWorth_2018_2026.csv", wide_csv.encode("utf-8"))
    self.assertEqual(parsed["kind"], "empower_balances_wide_csv")
    # Summary columns (Assets, Liabilities, Net Worth) must be skipped so nothing is double-counted!
    self.assertEqual(len(parsed["accounts"]), 4)
    # Positive Credit/Mortgage must be auto-negated so sum matches Net Worth ($811,000)!
    total_latest = sum(a["currentValue"] for a in parsed["accounts"].values())
    self.assertAlmostEqual(total_latest, 811000.00)
    self.assertLess(parsed["accounts"]["MORTGAGE"]["currentValue"], 0)
    self.assertLess(parsed["accounts"]["CREDIT"]["currentValue"], 0)
    self.assertEqual(len(parsed["balanceHistory"]), 12)

  def test_empower_collision_free_ids_classifiers_and_sweeps(self) -> None:
    # Regression tests covering every real-world Empower Personal Dashboard edge case (anonymized):
    # - 6 CDs + 2 HSAs with identical >28-char prefixes must NOT collide
    # - Citi Savings must classify as cash (not Credit Card liability!)
    # - Long hex SnapTrade ID containing "457" must NOT misclassify as 401(k)
    # - Core cash sweeps in Securities Trades / Transfers / negative Deposits -> isSweep=True
    # - 401(k) ExchangeIn/ExchangeOut -> transfer (not contribution/withdrawal)
    # - Savings auto-transfer -> transfer_out; miscategorized You Sold under Transfers -> trade_sell
    self.assertEqual(classify_account_type("Citi Accelerate Savings - Ending in 7164"), ("Cash & Banking", "cash"))
    self.assertEqual(classify_account_type("Citi Double Cash Card - 5149"), ("Credit Card", "liability"))
    self.assertEqual(classify_account_type("Alex Saving"), ("Cash & Banking", "cash"))
    self.assertEqual(classify_account_type("Alex Stock"), ("Individual Brokerage", "taxable"))
    self.assertEqual(classify_account_type("Trading (Sample Owner) ( - Ending in 6607"), ("Individual Brokerage", "taxable"))
    self.assertEqual(classify_account_type("Vftc Tr Employer Llc Fbo Sample - Ending in 3037"), ("401(k)", "tax_deferred"))
    # Opaque 64-char hex account number containing "457" must never trigger 457(b) rule
    hex_with_457 = "52CE43B7BB2E07C8C07F2DA3870BF0982DF8D9A0D54C7B01A37D5C34576C49D1"
    self.assertEqual(classify_account_type("XXXXXXX7164", hex_with_457), ("Account", "other"))

    emp_csv = "\n".join([
        "Date,Account,Description,Category,Tags,Amount",
        "2026-01-02,Certificate Of Deposit - Ending in 1001,Interest Payment,Interest,,12.50",
        "2026-01-02,Certificate Of Deposit - Ending in 1002,Interest Payment,Interest,,12.50",
        "2026-01-02,Certificate Of Deposit - Ending in 1003,Interest Payment,Interest,,12.50",
        "2026-01-02,Certificate Of Deposit - Ending in 1004,Interest Payment,Interest,,12.50",
        "2026-01-02,Certificate Of Deposit - Ending in 1005,Interest Payment,Interest,,12.50",
        "2026-01-02,Certificate Of Deposit - Ending in 1006,Interest Payment,Interest,,12.50",
        "2026-01-03,Health Savings Account (hsa) - Ending in 1606,Fdic Insured Deposit At Citibank Hsa Not Covered By Sipc - Purchase Into Core Account,Deposits,,-150.00",
        "2026-01-03,Health Savings Account (hsa) - Ending in  Plan,Interest Earned Fdic Insured Deposit,Investment Income,,3.25",
        "2026-01-04,Citi Accelerate Savings - Ending in 7164,Monthly Interest,Interest,,44.00",
        "2026-01-05,Alex IRA,Fidelity Government Money Market - Redemption From Core Account,Securities Trades,,250.00",
        "2026-01-05,Alex IRA,Fidelity Government Money Market - Purchase Into Core Account,Transfers,,-250.00",
        "2026-01-06,Alex IRA,Sample Etf - You Sold Ex-div Date 01/10/26,Transfers,,1200.00",
        "2026-01-07,Vftc Tr Employer Llc Fbo Sample - Ending in 3037,Pimco Stable Inc - Exchangein,Other Income,,5000.00",
        "2026-01-07,Vftc Tr Employer Llc Fbo Sample - Ending in 3037,Small Cap Index - Exchangeout,Other Expenses,,-5000.00",
        "2026-01-08,Alex BOA Checking - 5753,Automatic Transfer To Sav 0251,Savings,,-400.00",
    ]) + "\n"

    parsed = parse_fidelity_file("2018-01-01 thru 2026-12-21 transactions.csv", emp_csv.encode("utf-8"))
    # All 12 distinct accounts preserved with ZERO ID collisions and ZERO corrupted masks!
    self.assertEqual(len(parsed["accounts"]), 12)
    for a in parsed["accounts"].values():
      self.assertNotIn("_IN_", a["maskedNumber"])
      self.assertNotIn("NDIN", a["maskedNumber"])

    by_desc = {t["description"]: t for t in parsed["transactions"]}
    # Sweeps tagged isSweep=True across Deposits, Securities Trades, and Transfers
    self.assertTrue(by_desc["Fdic Insured Deposit At Citibank Hsa Not Covered By Sipc - Purchase Into Core Account"]["isSweep"])
    self.assertEqual(by_desc["Fdic Insured Deposit At Citibank Hsa Not Covered By Sipc - Purchase Into Core Account"]["category"], "sweep_buy")
    self.assertTrue(by_desc["Fidelity Government Money Market - Redemption From Core Account"]["isSweep"])
    self.assertTrue(by_desc["Fidelity Government Money Market - Purchase Into Core Account"]["isSweep"])
    # FDIC interest stays interest (isSweep=False!)
    self.assertFalse(by_desc["Interest Earned Fdic Insured Deposit"]["isSweep"])
    self.assertEqual(by_desc["Interest Earned Fdic Insured Deposit"]["category"], "interest")
    # Miscategorized You Sold under Transfers becomes trade_sell
    self.assertEqual(by_desc["Sample Etf - You Sold Ex-div Date 01/10/26"]["category"], "trade_sell")
    # 401k ExchangeIn / ExchangeOut become transfers (not cash flow contrib/withdrawal!)
    self.assertEqual(by_desc["Pimco Stable Inc - Exchangein"]["category"], "transfer_in")
    self.assertEqual(by_desc["Small Cap Index - Exchangeout"]["category"], "transfer_out")
    # Savings automatic transfer becomes transfer_out
    self.assertEqual(by_desc["Automatic Transfer To Sav 0251"]["category"], "transfer_out")

  def test_empower_3tier_account_linking_and_cross_source_dedup(self) -> None:
    # Pre-populate vault with 3 SnapTrade accounts:
    # 1) Masked Citi savings (last-4 7164, wrongly typed 401(k) by legacy bug) -> Tier 1 Last-4 match
    # 2) Fidelity "ALEX IRA" (exact name match) -> Tier 2 Name match
    # 3) Fidelity "SPOUSE IRA" (aliased in Empower as "Sam IRA", 6 overlapping txs) -> Tier 3 Tx Fingerprint match
    vault = empty_vault()
    vault["accounts"] = {
        "ST_CITI_HEX_7164": {
            "id": "ST_CITI_HEX_7164", "snapTradeId": "uuid-citi", "number": "HEX7164",
            "maskedNumber": "****7164", "name": "XXXXXXX7164", "type": "401(k)",
            "taxBucket": "tax_deferred", "institution": "Citi", "currentValue": 12000.0, "asOf": "2026-12-21",
        },
        "FID_IRA_1": {
            "id": "FID_IRA_1", "snapTradeId": "uuid-ira1", "number": "11400001",
            "maskedNumber": "****0001", "name": "ALEX IRA", "type": "Traditional IRA",
            "taxBucket": "tax_deferred", "institution": "Fidelity", "currentValue": 85000.0, "asOf": "2026-12-21",
        },
        "FID_IRA_2": {
            "id": "FID_IRA_2", "snapTradeId": "uuid-ira2", "number": "15500002",
            "maskedNumber": "****0002", "name": "SPOUSE IRA", "type": "Traditional IRA",
            "taxBucket": "tax_deferred", "institution": "Fidelity", "currentValue": 64000.0, "asOf": "2026-12-21",
        },
    }
    vault["transactions"] = [
        {"id": "st_c1", "date": "2026-06-30", "accountId": "ST_CITI_HEX_7164", "accountName": "XXXXXXX7164", "action": "INTEREST", "category": "interest", "amount": 42.10},
        {"id": "st_i1", "date": "2026-05-15", "accountId": "FID_IRA_1", "accountName": "ALEX IRA", "action": "DIVIDEND", "category": "dividend", "symbol": "VOO", "amount": 310.25},
        {"id": "st_s1", "date": "2026-01-10", "accountId": "FID_IRA_2", "accountName": "SPOUSE IRA", "action": "BUY", "category": "trade_buy", "symbol": "VTI", "amount": -1111.11},
        {"id": "st_s2", "date": "2026-02-10", "accountId": "FID_IRA_2", "accountName": "SPOUSE IRA", "action": "BUY", "category": "trade_buy", "symbol": "VTI", "amount": -1222.22},
        {"id": "st_s3", "date": "2026-03-10", "accountId": "FID_IRA_2", "accountName": "SPOUSE IRA", "action": "BUY", "category": "trade_buy", "symbol": "VTI", "amount": -1333.33},
        {"id": "st_s4", "date": "2026-04-10", "accountId": "FID_IRA_2", "accountName": "SPOUSE IRA", "action": "BUY", "category": "trade_buy", "symbol": "VTI", "amount": -1444.44},
        {"id": "st_s5", "date": "2026-05-10", "accountId": "FID_IRA_2", "accountName": "SPOUSE IRA", "action": "SELL", "category": "trade_sell", "symbol": "VTI", "amount": 2555.55},
        {"id": "st_s6", "date": "2026-06-10", "accountId": "FID_IRA_2", "accountName": "SPOUSE IRA", "action": "DIVIDEND", "category": "dividend", "symbol": "VTI", "amount": 98.76},
    ]

    emp_csv = "\n".join([
        "Date,Account,Description,Category,Tags,Amount",
        # Pre-SnapTrade historical rows (2020) -> MUST be added onto linked accounts!
        "2020-03-01,Citi Accelerate Savings - Ending in 7164,Interest Payment,Interest,,18.50",
        "2020-04-01,Alex IRA,Old Dividend,Investment Income,,150.00",
        "2020-05-01,Sam IRA,Old Contribution,Retirement Contributions,,6000.00",
        # Overlapping 2026 rows -> MUST deduplicate against SnapTrade (and enrich empowerCategory)!
        "2026-06-30,Citi Accelerate Savings - Ending in 7164,Interest Payment,Interest,,42.10",
        "2026-05-15,Alex IRA,VOO Dividend,Investment Income,,310.25",
        "2026-01-10,Sam IRA,Buy VTI,Securities Trades,,-1111.11",
        "2026-02-10,Sam IRA,Buy VTI,Securities Trades,,-1222.22",
        "2026-03-10,Sam IRA,Buy VTI,Securities Trades,,-1333.33",
        "2026-04-10,Sam IRA,Buy VTI,Securities Trades,,-1444.44",
        "2026-05-10,Sam IRA,Sell VTI,Securities Trades,,2555.55",
        "2026-06-10,Sam IRA,VTI Div,Investment Income,,98.76",
        # Standalone external Empower-only account
        "2022-07-04,Discover It Card - Ending in 9984,Coffee Shop,Restaurants,,-7.50",
    ]) + "\n"

    parsed = parse_fidelity_file("2018-01-01 thru 2026-12-21 transactions.csv", emp_csv.encode("utf-8"))
    summary = merge_parsed_into_vault(vault, parsed)

    # All 3 SnapTrade accounts linked + 1 external Discover account = 4 total (NOT 7!)
    self.assertEqual(summary["accountsLinked"], 3)
    self.assertEqual(summary["crossSourceDedup"], 8)
    self.assertEqual(summary["added"], 4)  # 3 historical rows + 1 Discover row
    self.assertEqual(len(vault["accounts"]), 4)
    self.assertEqual(len(vault["transactions"]), 12)  # 8 SnapTrade + 4 non-overlapping Empower

    # Masked Citi name enriched + misclassified 401(k) repaired to Cash & Banking / cash!
    citi = vault["accounts"]["ST_CITI_HEX_7164"]
    self.assertEqual(citi["name"], "Citi Accelerate Savings - Ending in 7164")
    self.assertEqual(citi["taxBucket"], "cash")
    self.assertEqual(citi["type"], "Cash & Banking")

    # Matched SnapTrade tx enriched with empowerCategory!
    st_i1 = next(t for t in vault["transactions"] if t["id"] == "st_i1")
    self.assertEqual(st_i1.get("empowerCategory"), "Investment Income")

    # Historical Sam IRA row attached directly to FID_IRA_2!
    hist_spouse = [t for t in vault["transactions"] if t["date"] == "2020-05-01"]
    self.assertEqual(len(hist_spouse), 1)
    self.assertEqual(hist_spouse[0]["accountId"], "FID_IRA_2")
    self.assertEqual(hist_spouse[0]["accountName"], "SPOUSE IRA")

    # Re-importing the exact same CSV is 100% idempotent
    s2 = merge_parsed_into_vault(vault, parsed)
    self.assertEqual(s2["added"], 0)
    self.assertEqual(s2["skippedDup"], 12)


class WatcherBuilderServerTests(unittest.TestCase):
  def test_downloads_filename_filter_and_watcher_auto_ingest(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      imp_dir = tmp / "imports"
      arch_dir = tmp / "archive"
      imp_dir.mkdir()
      arch_dir.mkdir()

      # Strict ~/Downloads filter should accept Fidelity & native Empower files and ignore random CSV/PDFs
      f_ok = tmp / "Portfolio_Positions_Dec-21-2026.csv"
      f_ok.write_text(SAMPLE_POSITIONS_CSV, encoding="utf-8")
      f_emp = tmp / "2018-01-01 thru 2026-12-21 transactions.csv"
      f_emp.write_text("Date,Account,Description,Category,Tags,Amount\n2026-01-01,Cash,Pay,Deposits,,100\n", encoding="utf-8")
      f_skip = tmp / "random_grocery_list.csv"
      f_skip.write_text("a,b\n1,2\n", encoding="utf-8")
      self.assertTrue(is_candidate_file(f_ok, strict_downloads_filter=True))
      self.assertTrue(is_candidate_file(f_emp, strict_downloads_filter=True))
      self.assertFalse(is_candidate_file(f_skip, strict_downloads_filter=True))

      # Drop real files into imports/ and run scan_now
      (imp_dir / "Portfolio_Positions_Dec-21-2026.csv").write_text(SAMPLE_POSITIONS_CSV, encoding="utf-8")
      (imp_dir / "Accounts_History.csv").write_text(SAMPLE_ACTIVITY_CSV, encoding="utf-8")

      vault = empty_vault()
      watcher = FidelityFolderWatcher(
          imports_dir=imp_dir,
          archive_dir=arch_dir,
          on_parsed=lambda parsed: merge_parsed_into_vault(vault, parsed),
      )
      res1 = watcher.scan_now()
      self.assertEqual(len(res1["ingested"]), 2)
      self.assertEqual(len(res1["errors"]), 0)
      self.assertEqual(len(vault["positions"]), 4)
      self.assertEqual(len(vault["transactions"]), 8)

      # Second scan with unchanged files should ingest 0
      res2 = watcher.scan_now()
      self.assertEqual(len(res2["ingested"]), 0)

  def test_builder_outputs_clean_standalone_html(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      out = Path(td) / "networth_dashboard.html"
      build_html(out)
      html = out.read_text(encoding="utf-8")
      self.assertIn("<title>MyNetWorth", html)
      self.assertIn("nw-canvas-base", html)
      self.assertIn("flow-canvas-base", html)
      self.assertIn("<!--__SERVER_STATE__-->", html)
      self.assertNotIn("__CSS_BUNDLE__", html)
      self.assertNotIn("__JS_BUNDLE__", html)
      self.assertNotIn("__SCHEMA_JSON__", html)

  def test_http_server_endpoints_and_security(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      html_path = tmp / "networth_dashboard.html"
      build_html(html_path)
      srv = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_path,
          vault_path=tmp / "vault.json",
          imports_dir=tmp / "imports",
          archive_dir=tmp / "archive",
      )
      port = srv.server_address[1]
      t = threading.Thread(target=srv.serve_forever, daemon=True)
      t.start()
      base = f"http://127.0.0.1:{port}"
      try:
        # 1. GET / hydrates server boot payload & supports gzip compression
        req_gz = urllib.request.Request(f"{base}/", headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req_gz) as resp:
          self.assertEqual(resp.status, 200)
          self.assertEqual(resp.headers.get("Content-Encoding"), "gzip")
          page = gzip.decompress(resp.read()).decode("utf-8")
          self.assertIn("nw-server-boot", page)

        # 2. POST /api/import supports both JSON base64 and raw binary octet-stream + X-Filename
        raw_req = urllib.request.Request(
            f"{base}/api/import",
            data=SAMPLE_POSITIONS_CSV.encode("utf-8"),
            headers={"Content-Type": "application/octet-stream", "X-Filename": "Portfolio_Positions_Dec-21-2026.csv"},
            method="POST",
        )
        with urllib.request.urlopen(raw_req) as resp:
          res = json.loads(resp.read().decode("utf-8"))
          self.assertTrue(res["ok"])
          self.assertEqual(res["summary"]["kind"], "positions_csv")
          self.assertEqual(res["summary"]["added"], 4)

        # 2b. Non-blocking async background import (?async=1 -> HTTP 202 + live progress status!)
        emp_rows = ["Date,Account,Description,Category,Tags,Amount"] + [
            f"2026-01-{(i % 28) + 1:02d},Alex Checking,Coffee {i},Restaurants,,-{5 + (i % 9)}.50"
            for i in range(1800)
        ]
        async_req = urllib.request.Request(
            f"{base}/api/import?async=1",
            data=("\n".join(emp_rows) + "\n").encode("utf-8"),
            headers={"Content-Type": "application/octet-stream", "X-Filename": "Empower_Async_Test.csv"},
            method="POST",
        )
        with urllib.request.urlopen(async_req, timeout=3) as resp:
          self.assertEqual(resp.status, 202)
          ares = json.loads(resp.read().decode("utf-8"))
          self.assertTrue(ares["ok"])
          self.assertTrue(ares["importing"])
          self.assertIn("importStatus", ares)

        # Poll /api/import/status until background import finishes
        deadline = time.monotonic() + 8.0
        final_ist = None
        while time.monotonic() < deadline:
          with urllib.request.urlopen(f"{base}/api/import/status", timeout=2) as r:
            final_ist = json.loads(r.read().decode("utf-8"))
            if not final_ist["importing"]:
              break
          time.sleep(0.05)
        self.assertIsNotNone(final_ist)
        self.assertFalse(final_ist["importing"])
        self.assertEqual(final_ist["percent"], 100)
        self.assertEqual(len(final_ist["lastSummaries"]), 1)
        self.assertEqual(final_ist["lastSummaries"][0]["added"], 1800)

        # 2b. Settings-only POST /api/vault returns compact ack without echoing full vault blob
        set_req = urllib.request.Request(
            f"{base}/api/vault",
            data=json.dumps({"settingsOnly": True, "settings": {"defaultTimeframe": "1Y"}}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(set_req, timeout=3) as resp:
          sres = json.loads(resp.read().decode("utf-8"))
          self.assertTrue(sres["ok"])
          self.assertNotIn("vault", sres)
        with urllib.request.urlopen(f"{base}/api/vault", timeout=3) as resp:
          vcheck = json.loads(resp.read().decode("utf-8"))
          self.assertEqual(vcheck["vault"]["settings"]["defaultTimeframe"], "1Y")

        # 3. Cross-origin POST is rejected (403)
        bad_req = urllib.request.Request(
            f"{base}/api/reset",
            data=b"{}",
            headers={"Content-Type": "application/json", "Origin": "https://evil.example.com"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
          urllib.request.urlopen(bad_req)
        self.assertEqual(ctx.exception.code, 403)

        # 4. Path traversal on /api/statements/ is rejected (400)
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
          urllib.request.urlopen(f"{base}/api/statements/..%2Fvault.json")
        self.assertEqual(ctx2.exception.code, 400)
      finally:
        srv.shutdown()
        srv.server_close()

  def test_snaptrade_hmac_oauth_sync_and_secret_redaction(self) -> None:
    test_consumer_key = "test_secret_consumer_key_99"
    verified_requests: list[str] = []

    class MockSnapTradeHandler(BaseHTTPRequestHandler):
      def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

      def _check_sig_and_read(self):
        parsed = urlparse(self.path)
        clen = int(self.headers.get("Content-Length") or "0")
        raw_body = self.rfile.read(clen) if clen > 0 else b""
        body = json.loads(raw_body.decode("utf-8")) if raw_body else None
        expected = compute_snaptrade_signature(test_consumer_key, parsed.path, parsed.query, body)
        got = self.headers.get("Signature") or ""
        if got != expected:
          self.send_response(401)
          self.end_headers()
          self.wfile.write(b'{"detail":"Invalid signature"}')
          return None
        verified_requests.append(f"{self.command} {parsed.path}")
        return (parsed, parse_qs(parsed.query), body)

      def _reply(self, obj: object, code: int = 200) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

      def do_POST(self) -> None:  # noqa: N802
        res = self._check_sig_and_read()
        if not res:
          return
        parsed, qs, body = res
        if parsed.path == "/snapTrade/registerUser":
          # Simulate real SnapTrade Personal key rejection!
          self._reply({
              "detail": "Personal SnapTrade keys are provisioned with their user automatically at signup. Use the OAuth bearer flow to access the API; registerUser is not available for personal keys."
          }, code=400)
        elif parsed.path == "/snapTrade/login":
          # Personal API Key omits userId/userSecret!
          assert "userId" not in qs and "userSecret" not in qs
          assert body.get("broker") == "FIDELITY"
          self._reply({"redirectURI": "https://connection.snaptrade.com/?authToken=mock_ok"})
        else:
          self.send_response(404)
          self.end_headers()

      def do_GET(self) -> None:  # noqa: N802
        res = self._check_sig_and_read()
        if not res:
          return
        parsed, qs, _ = res
        assert "userId" not in qs and "userSecret" not in qs
        # Explicitly reject deprecated v1 endpoints just like live SnapTrade Personal accounts!
        if parsed.path in ("/accounts",) or parsed.path.endswith(("/holdings", "/balances", "/activities", "/orders")):
          self._reply({"detail": "This endpoint is no longer available for your account."}, code=403)
          return

        if parsed.path == "/authorizations":
          self._reply([
              {"id": "conn-1", "brokerage": {"name": "Fidelity", "display_name": "Fidelity"}},
              {"id": "conn-2", "brokerage": {"name": "Schwab", "display_name": "Schwab"}},
          ])
        elif parsed.path == "/accounts/all":
          self._reply({
              "results": [
                  {"kind": "investment", "id": "acct-uuid-1", "connection_id": "conn-1", "display_name": "Individual - TOD", "institution_account_id": "Z12345678", "masked_account_number": "•••5678", "raw_type": "INDIVIDUAL", "status": "open", "net_value": {"amount": "59500.00", "currency": "USD"}},
                  {"kind": "investment", "id": "acct-uuid-2", "connection_id": "conn-2", "display_name": "Roth IRA", "institution_account_id": "234567890", "masked_account_number": "•••7890", "raw_type": "ROTH_IRA", "status": "open", "net_value": {"amount": "31000.00", "currency": "USD"}},
              ]
          })
        elif parsed.path == "/accounts/acct-uuid-1/balances/v2":
          self._reply({
              "account_id": "acct-uuid-1",
              "cash_or_margin": "cash",
              "net_value": {"amount": "59500.00", "currency": "USD"},
              "cash": [{"currency": "USD", "amount": "4500.00"}],
          })
        elif parsed.path == "/accounts/acct-uuid-2/balances/v2":
          self._reply({
              "account_id": "acct-uuid-2",
              "cash_or_margin": "cash",
              "net_value": {"amount": "31000.00", "currency": "USD"},
              "cash": [{"currency": "USD", "amount": "1000.00"}],
          })
        elif parsed.path == "/accounts/acct-uuid-1/positions/all":
          self._reply({
              "results": [
                  {"instrument": {"kind": "etf", "symbol": "VOO", "raw_symbol": "VOO", "description": "VANGUARD S&P 500 ETF"}, "units": "100", "price": "550.00", "cost_basis": "440.00", "currency": "USD", "cash_equivalent": False},
                  {"instrument": {"kind": "mutualfund", "symbol": "SPAXX", "raw_symbol": "SPAXX", "description": "FIDELITY GOVERNMENT MONEY MARKET"}, "units": "4500.00", "price": "1.00", "cost_basis": "1.00", "currency": "USD", "cash_equivalent": True},
              ]
          })
        elif parsed.path == "/accounts/acct-uuid-2/positions/all":
          self._reply({
              "results": [
                  {"instrument": {"kind": "stock", "symbol": "NVDA", "raw_symbol": "NVDA", "description": "NVIDIA CORP"}, "units": "200", "price": "150.00", "cost_basis": "100.00", "currency": "USD", "cash_equivalent": False},
              ]
          })
        elif parsed.path == "/accounts/acct-uuid-1/orders/all":
          self._reply({
              "results": [
                  {
                      "brokerage_order_id": "ord-99",
                      "status": "EXECUTED",
                      "order_type": {"kind": "limit", "limit_price": "550.00"},
                      "total_quantity": "10",
                      "filled_quantity": "10",
                      "execution_price": "550.00",
                      "time_placed": "2026-12-20T15:30:00Z",
                      "legs": [{"action": "BUY", "instrument": {"kind": "etf", "symbol": "VOO", "description": "VANGUARD S&P 500 ETF"}}],
                  }
              ]
          })
        elif parsed.path == "/accounts/acct-uuid-2/orders/all":
          self._reply({"results": []})
        elif parsed.path == "/accounts/acct-uuid-1/balanceHistory":
          self._reply({
              "currency": "USD",
              "history": [
                  {"date": "2026-10-31", "total_value": "55000.00"},
                  {"date": "2026-11-30", "total_value": "57800.00"},
              ],
          })
        elif parsed.path == "/accounts/acct-uuid-2/balanceHistory":
          self._reply({"currency": "USD", "history": []})
        elif parsed.path == "/accounts/acct-uuid-1/transactions":
          offset = int((qs.get("offset") or ["0"])[0])
          if offset == 0:
            self._reply({
                "data": [
                    {"transaction_id": "act-1", "type": "BUY", "date": "2026-02-10T14:00:00Z", "units": "20", "price": "120.00", "amount": "-2400.00", "fee": "0.00", "description": "Buy NVDA", "instrument": {"kind": "stock", "symbol": "NVDA", "description": "NVIDIA CORP"}},
                    {"transaction_id": "act-2", "type": "SELL", "date": "2026-05-15T15:00:00Z", "units": "-20", "price": "150.00", "amount": "2999.80", "fee": "0.20", "description": "Sell NVDA", "instrument": {"kind": "stock", "symbol": "NVDA", "description": "NVIDIA CORP"}},
                ],
                "pagination": {"offset": 0, "limit": 1000, "total": 2},
            })
          else:
            self._reply({"data": [], "pagination": {"offset": offset, "limit": 1000, "total": 2}})
        elif parsed.path == "/accounts/acct-uuid-2/transactions":
          self._reply({"data": [{"transaction_id": "act-3", "type": "DIVIDEND", "date": "2026-06-28T00:00:00Z", "amount": "145.50", "units": "0", "fee": "0", "description": "VOO Div", "instrument": {"kind": "etf", "symbol": "VOO"}}], "pagination": {"offset": 0, "limit": 1000, "total": 1}})
        else:
          self.send_response(404)
          self.end_headers()

    mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockSnapTradeHandler)
    mock_port = mock_srv.server_address[1]
    mock_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
    mock_thread.start()

    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      html_path = tmp / "networth_dashboard.html"
      st_cfg_path = tmp / "snaptrade_config.json"
      build_html(html_path)
      srv = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_path,
          vault_path=tmp / "vault.json",
          imports_dir=tmp / "imports",
          archive_dir=tmp / "archive",
          snaptrade_config_path=st_cfg_path,
          snaptrade_base_url=f"http://127.0.0.1:{mock_port}",
      )
      port = srv.server_address[1]
      t = threading.Thread(target=srv.serve_forever, daemon=True)
      t.start()
      base = f"http://127.0.0.1:{port}"
      try:
        # 1. Configure Personal API Key (default) -> verifies via GET /accounts without calling registerUser!
        cfg_req = urllib.request.Request(
            f"{base}/api/snaptrade/config",
            data=json.dumps({"clientId": "DEMO_CLIENT", "consumerKey": test_consumer_key, "brokerSlug": "FIDELITY"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(cfg_req) as r:
          cfg_res = json.loads(r.read().decode())
          self.assertTrue(cfg_res["ok"])
          self.assertEqual(cfg_res["snaptrade"]["authMode"], "personal")
          self.assertTrue(cfg_res["snaptrade"]["registered"])
          self.assertEqual(cfg_res["snaptrade"]["connectedAccountsCount"], 2)
          self.assertNotIn("POST /snapTrade/registerUser", verified_requests)
          self.assertNotIn("consumerKey", cfg_res["snaptrade"])
          self.assertNotIn("userSecret", cfg_res["snaptrade"])

        # 1b. Even if user selected "commercial" with a Personal key, auto-fallback to Personal succeeds!
        fb_req = urllib.request.Request(
            f"{base}/api/snaptrade/config",
            data=json.dumps({"authMode": "commercial", "clientId": "DEMO_CLIENT", "consumerKey": test_consumer_key}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(fb_req) as r:
          fb_res = json.loads(r.read().decode())
          self.assertTrue(fb_res["ok"])
          self.assertEqual(fb_res["snaptrade"]["authMode"], "personal")

        # 1c. Regression test for non-reentrant lock deadlock: updating autoSyncMinutes
        # without changing keys must NOT deadlock self._lock!
        t0 = time.monotonic()
        upd_req = urllib.request.Request(
            f"{base}/api/snaptrade/config",
            data=json.dumps({"autoSyncMinutes": 60}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(upd_req, timeout=3) as r:
          upd_res = json.loads(r.read().decode())
          self.assertTrue(upd_res["ok"])
          self.assertEqual(upd_res["snaptrade"]["autoSyncMinutes"], 60)
        self.assertLess(time.monotonic() - t0, 1.0)

        # Confirm 0600 file permissions on snaptrade_config.json
        mode = stat.S_IMODE(os.stat(st_cfg_path).st_mode)
        self.assertEqual(mode, 0o600)

        # 2. Generate Fidelity OAuth Connection Portal URL (Personal mode)
        conn_req = urllib.request.Request(f"{base}/api/snaptrade/connect", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(conn_req) as r:
          conn_res = json.loads(r.read().decode())
          self.assertTrue(conn_res["ok"])
          self.assertIn("connection.snaptrade.com", conn_res["redirectURI"])

        # 3. Non-blocking background sync (POST /api/snaptrade/sync returns HTTP 202 immediately!)
        t_async = time.monotonic()
        sync_req = urllib.request.Request(f"{base}/api/snaptrade/sync", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(sync_req, timeout=3) as r:
          self.assertEqual(r.status, 202)
          s_init = json.loads(r.read().decode())
          self.assertTrue(s_init["ok"])
          self.assertTrue(s_init["syncing"])
        self.assertLess(time.monotonic() - t_async, 0.5)

        # Poll /api/vault while background sync runs (must never block!) until syncing=False
        deadline = time.monotonic() + 5.0
        final_vault = None
        final_st = None
        while time.monotonic() < deadline:
          with urllib.request.urlopen(f"{base}/api/vault", timeout=2) as r:
            v_res = json.loads(r.read().decode())
            final_vault = v_res["vault"]
            final_st = v_res["snaptrade"]
            if not final_st["syncing"] and final_st["lastSyncAt"]:
              break
          time.sleep(0.08)

        self.assertIsNotNone(final_st)
        self.assertFalse(final_st["syncing"])
        self.assertIsNone(final_st["lastSyncError"])
        s1_sum = final_st["lastSyncSummary"]
        self.assertEqual(s1_sum["accountCount"], 2)
        self.assertEqual(s1_sum["positionCount"], 4)
        self.assertEqual(s1_sum["transactionCount"], 3)
        self.assertEqual(s1_sum["balancePoints"], 4)
        self.assertEqual(s1_sum["institutions"], ["Charles Schwab", "Fidelity"])
        self.assertEqual(final_st["connectedInstitutions"], ["Charles Schwab", "Fidelity"])
        self.assertAlmostEqual(final_vault["accounts"]["Z12345678"]["currentValue"], 59500.0)
        self.assertEqual(final_vault["accounts"]["Z12345678"]["institution"], "Fidelity")
        self.assertAlmostEqual(final_vault["accounts"]["234567890"]["currentValue"], 31000.0)
        self.assertEqual(final_vault["accounts"]["234567890"]["institution"], "Charles Schwab")
        self.assertEqual(len(final_vault["orders"]), 1)

        # 4. Second sync (?wait=1) deduplicates transactions cleanly!
        sync_req2 = urllib.request.Request(f"{base}/api/snaptrade/sync?wait=1", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(sync_req2) as r:
          s2 = json.loads(r.read().decode())
          self.assertEqual(len(s2["vault"]["transactions"]), 3)
          self.assertGreaterEqual(s2["summary"]["skippedDup"], 3)

        self.assertGreaterEqual(len(verified_requests), 10)
      finally:
        srv.shutdown()
        srv.server_close()
        mock_srv.shutdown()
        mock_srv.server_close()

  def test_snaptrade_par_quoted_cd_balance_repair_and_fdic_sweeps(self) -> None:
    # Regression test for SnapTrade /balanceHistory 100x par-quoted brokered CD bug
    # and Fidelity FDIC* core-account sweeps (anonymized).
    vault = empty_vault()
    vault["accounts"]["IRA1"] = {
        "id": "IRA1", "snapTradeId": "u1", "name": "Sample IRA", "type": "Traditional IRA",
        "taxBucket": "tax_deferred", "institution": "Fidelity", "currentValue": 510000.0, "asOf": "2026-12-21",
    }
    vault["positions"] = [
        {"accountId": "IRA1", "accountName": "Sample IRA", "symbol": "46661TEST", "quantity": 400000.0, "lastPrice": 0.975, "currentValue": 390000.0, "asOf": "2026-12-21"},
        {"accountId": "IRA1", "accountName": "Sample IRA", "symbol": "FDIC00001", "quantity": 0.01, "lastPrice": 1.0, "currentValue": 0.01, "isCoreCash": True, "asOf": "2026-12-21"},
    ]
    # 1) Closed CD (bought 2026-03-24 @ 100.00 par for $100k, sold 2026-03-26 @ 99.60)
    # 2) Held CD (bought 2026-08-20 @ 100.00 par for $400k, held on 2026-08-24 at 0.975 -> 4-day ramp)
    # 3) FDIC00001 core sweeps wrongly tagged trade_buy/trade_sell + interest
    vault["transactions"] = [
        {"id": "st_1", "date": "2026-03-24", "accountId": "IRA1", "action": "BUY: CD 1", "category": "trade_buy", "isSweep": False, "symbol": "85628TEST", "quantity": 100000.0, "price": 100.0, "amount": -100000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_2", "date": "2026-03-26", "accountId": "IRA1", "action": "SELL: CD 1", "category": "trade_sell", "isSweep": False, "symbol": "85628TEST", "quantity": -100000.0, "price": 99.6, "amount": 99600.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_3", "date": "2026-08-20", "accountId": "IRA1", "action": "BUY: CD 2", "category": "trade_buy", "isSweep": False, "symbol": "46661TEST", "quantity": 400000.0, "price": 100.0, "amount": -400000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_4", "date": "2026-03-24", "accountId": "IRA1", "action": "SELL: REDEMPTION FROM CORE ACCOUNT FDIC INSURED DEPOSIT", "category": "trade_sell", "isSweep": False, "symbol": "FDIC00001", "quantity": -100000.0, "price": 1.0, "amount": 100000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_5", "date": "2026-03-31", "accountId": "IRA1", "action": "INTEREST: FDIC INSURED DEPOSIT", "category": "interest", "isSweep": False, "symbol": "FDIC00001", "quantity": 0.0, "price": 0.0, "amount": 12.5, "accountTypeFlag": "SnapTrade"},
    ]
    # Simulate SnapTrade /balanceHistory:
    # - 2026-03-23: true $500k
    # - 2026-03-24: true $500k + 100k * (100 - 1) = $10,400,000
    # - 2026-03-25: midpoint (bad_px=99.8, true_px=0.998 -> excess = 100k * 98.802 = $9,880,200) -> $10,380,200
    # - 2026-03-26: sold -> true $500k
    # - 2026-08-20: held CD bought -> true $510k + 400k * (100 - 1) = $40,110,000
    # - 2026-08-22: midpoint of 4-day ramp to 2026-08-24 (bad_px=50.4875, true_px=0.9875 -> excess = 400k * 49.5 = $19,800,000) -> $20,310,000
    # - 2026-08-24: final anchor -> true $510k
    vault["balanceHistory"] = [
        {"date": "2026-03-23", "accountId": "IRA1", "balance": 500000.0, "source": "snaptrade_api"},
        {"date": "2026-03-24", "accountId": "IRA1", "balance": 10400000.0, "source": "snaptrade_api"},
        {"date": "2026-03-25", "accountId": "IRA1", "balance": 10380200.0, "source": "snaptrade_api"},
        {"date": "2026-03-26", "accountId": "IRA1", "balance": 500000.0, "source": "snaptrade_api"},
        {"date": "2026-08-20", "accountId": "IRA1", "balance": 40110000.0, "source": "snaptrade_api"},
        {"date": "2026-08-22", "accountId": "IRA1", "balance": 20310000.0, "source": "snaptrade_api"},
        {"date": "2026-08-24", "accountId": "IRA1", "balance": 510000.0, "source": "snaptrade_api"},
    ]

    rep1 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep1["balancePointsFixed"], 4)
    self.assertEqual(rep1["parTxPricesFixed"], 3)
    self.assertEqual(rep1["fdicSweepsFixed"], 1)

    by_date = {pt["date"]: pt["balance"] for pt in vault["balanceHistory"]}
    self.assertAlmostEqual(by_date["2026-03-24"], 500000.0, places=2)
    self.assertAlmostEqual(by_date["2026-03-25"], 500000.0, places=2)
    self.assertAlmostEqual(by_date["2026-08-20"], 510000.0, places=2)
    self.assertAlmostEqual(by_date["2026-08-22"], 510000.0, places=2)

    by_tid = {t["id"]: t for t in vault["transactions"]}
    self.assertAlmostEqual(by_tid["st_1"]["price"], 1.0, places=4)
    self.assertAlmostEqual(by_tid["st_2"]["price"], 0.996, places=4)
    self.assertAlmostEqual(by_tid["st_3"]["price"], 1.0, places=4)
    self.assertTrue(by_tid["st_4"]["isSweep"])
    self.assertEqual(by_tid["st_4"]["category"], "sweep_sell")
    self.assertFalse(by_tid["st_5"]["isSweep"])
    self.assertEqual(by_tid["st_5"]["category"], "interest")

    # Running repair a second time must be 100% idempotent (zero changes)!
    rep2 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep2, {"balancePointsFixed": 0, "parTxPricesFixed": 0, "fdicSweepsFixed": 0, "institutionsFixed": 0, "bankingFixed": 0, "dayGainsFixed": 0})

  def test_multi_institution_normalization_and_repair(self) -> None:
    self.assertEqual(normalize_institution_name("Schwab"), "Charles Schwab")
    self.assertEqual(normalize_institution_name("CHARLES SCHWAB"), "Charles Schwab")
    self.assertEqual(normalize_institution_name("BofA"), "Bank of America")
    self.assertEqual(normalize_institution_name("Bank of America"), "Bank of America")
    self.assertEqual(normalize_institution_name("Citibank"), "Citi")
    self.assertEqual(normalize_institution_name("Citi"), "Citi")
    self.assertEqual(normalize_institution_name("Fidelity Investments"), "Fidelity")
    self.assertEqual(normalize_institution_name("IBKR"), "Interactive Brokers")
    self.assertEqual(normalize_institution_name("Amex"), "American Express")
    self.assertEqual(normalize_institution_name("JPMorgan Chase"), "Chase")

    vault = empty_vault()
    vault["accounts"] = {
        "A1": {"id": "A1", "name": "Schwab 401K", "institution": "Schwab", "currentValue": 10000.0},
        "A2": {"id": "A2", "name": "Citi Savings", "institution": "Citibank", "currentValue": 5000.0},
        "A3": {"id": "A3", "name": "BofA Checking", "institution": "BofA", "currentValue": 3000.0},
        "A4": {"id": "A4", "name": "Fidelity IRA", "institution": "Fidelity", "currentValue": 20000.0},
    }
    rep1 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep1["institutionsFixed"], 3)
    self.assertEqual(vault["accounts"]["A1"]["institution"], "Charles Schwab")
    self.assertEqual(vault["accounts"]["A2"]["institution"], "Citi")
    self.assertEqual(vault["accounts"]["A3"]["institution"], "Bank of America")
    self.assertEqual(vault["accounts"]["A4"]["institution"], "Fidelity")
    rep2 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep2["institutionsFixed"], 0)

  def test_snaptrade_reverse_split_cusip_balance_repair(self) -> None:
    # Regression test for SnapTrade /balanceHistory phantom-short bug caused by
    # a 1-for-10 reverse split recorded on two identifiers (+10,000 SYM / -100,000 old CUSIP).
    vault = empty_vault()
    vault["accounts"]["A401K"] = {
        "id": "A401K", "snapTradeId": "u401", "name": "401K", "type": "401(k)",
        "taxBucket": "tax_deferred", "institution": "Charles Schwab",
        "currentValue": 500000.0, "cashValue": 500000.0, "asOf": "2026-07-05",
    }
    vault["positions"] = [
        {"accountId": "A401K", "accountName": "401K", "symbol": "CASH", "quantity": 500000.0, "lastPrice": 1.0, "currentValue": 500000.0, "isCoreCash": True, "asOf": "2026-07-05"},
    ]
    # True history:
    # - 2026-01-01: $200k cash + 0 shares (later deposits +$300k on 2026-06-01 -> $500k)
    # - 2026-06-23: BUY 100,000 XYZ @ $2.50 = -$250,000 (cash $250k + $250k XYZ = $500k)
    # - 2026-06-29: 1-for-10 reverse split (+10,000 XYZ / -100,000 53656TEST)
    # - 2026-07-01: SELL 10,000 XYZ @ $25.00 = +$250,000 (back to $500k cash)
    vault["transactions"] = [
        {"id": "t0", "date": "2026-06-01", "accountId": "A401K", "action": "TRANSFER", "category": "transfer_in", "isSweep": False, "symbol": "SCHFDX0", "quantity": 0.0, "price": 0.0, "amount": 300000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "t1", "date": "2026-06-23", "accountId": "A401K", "action": "BUY: TEST 2X ETF", "category": "trade_buy", "isSweep": False, "symbol": "XYZ", "quantity": 100000.0, "price": 2.50, "amount": -250000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "t2", "date": "2026-06-29", "accountId": "A401K", "action": "SPLIT: TEST 2X ETF", "category": "corporate_action", "isSweep": False, "symbol": "XYZ", "quantity": 10000.0, "price": 0.0, "amount": 0.0, "accountTypeFlag": "SnapTrade"},
        {"id": "t3", "date": "2026-06-29", "accountId": "A401K", "action": "SPLIT: TEST 2X ETF REVERSE SPLIT", "category": "corporate_action", "isSweep": False, "symbol": "53656TEST", "quantity": -100000.0, "price": 0.0, "amount": 0.0, "accountTypeFlag": "SnapTrade"},
        {"id": "t4", "date": "2026-07-01", "accountId": "A401K", "action": "SELL: TEST 2X ETF", "category": "trade_sell", "isSweep": False, "symbol": "XYZ", "quantity": -10000.0, "price": 25.00, "amount": 250000.0, "accountTypeFlag": "SnapTrade"},
    ]
    # Corrupted SnapTrade /balanceHistory (phantom -100,000 XYZ before 2026-06-23 -> -$800k on Jan 1!)
    vault["balanceHistory"] = [
        {"date": "2026-01-01", "accountId": "A401K", "balance": -800000.0, "source": "snaptrade_api"},
        {"date": "2026-06-22", "accountId": "A401K", "balance": 250000.0, "source": "snaptrade_api"},
        {"date": "2026-06-24", "accountId": "A401K", "balance": 250000.0, "source": "snaptrade_api"},
        {"date": "2026-06-29", "accountId": "A401K", "balance": 500000.0, "source": "snaptrade_api"},
        {"date": "2026-07-01", "accountId": "A401K", "balance": 500000.0, "source": "snaptrade_api"},
    ]

    rep1 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep1["balancePointsFixed"], 3)
    by_d = {pt["date"]: pt["balance"] for pt in vault["balanceHistory"]}
    self.assertAlmostEqual(by_d["2026-01-01"], 200000.0, places=2)
    self.assertAlmostEqual(by_d["2026-06-22"], 500000.0, places=2)
    self.assertAlmostEqual(by_d["2026-06-24"], 500000.0, places=2)
    self.assertAlmostEqual(by_d["2026-06-29"], 500000.0, places=2)

    # Second pass must be 100% idempotent
    rep2 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep2["balancePointsFixed"], 0)

    # Regression test 2: Non-core Cash & Core brokered CD (e.g. 69355NPP4 in cashValue with
    # isCoreCash=False) + unsettled intraday trades NOT yet in /transactions or /orders must
    # NEVER double-count the CD or inject phantom shorts into pre-split 2026-01-01 history,
    # and must self-heal legacy splitRepairVersion==2 corrupted points to v3!
    vault2 = empty_vault()
    vault2["accounts"]["A401K"] = {
        "id": "A401K", "snapTradeId": "u401", "name": "401K", "type": "401(k)",
        "taxBucket": "tax_deferred", "institution": "Charles Schwab",
        "currentValue": 600000.0, "cashValue": 500000.0, "investedValue": 100000.0,
        "asOf": "2026-12-29",
    }
    vault2["positions"] = [
        {"accountId": "A401K", "accountName": "401K", "symbol": "69355NPP4",
         "description": "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US",
         "quantity": 5000.0, "lastPrice": 100.0, "currentValue": 500000.0,
         "assetClass": "Cash & Core", "isCoreCash": False, "asOf": "2026-12-29"},
        {"accountId": "A401K", "accountName": "401K", "symbol": "TSLZ",
         "description": "T-REX 2X Inverse Tesla ETF",
         "quantity": 10000.0, "lastPrice": 10.0, "currentValue": 100000.0,
         "assetClass": "US Index & ETFs", "isCoreCash": False, "asOf": "2026-12-29"},
    ]
    vault2["transactions"] = [
        {"id": "s0", "date": "2026-06-01", "accountId": "A401K", "action": "TRANSFER", "category": "transfer_in", "isSweep": False, "symbol": "SCHFDX0", "quantity": 0.0, "price": 0.0, "amount": 300000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "s1", "date": "2026-06-23", "accountId": "A401K", "action": "BUY: TEST 2X ETF", "category": "trade_buy", "isSweep": False, "symbol": "XYZ", "quantity": 100000.0, "price": 2.50, "amount": -250000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "s2", "date": "2026-06-29", "accountId": "A401K", "action": "SPLIT: TEST 2X ETF", "category": "corporate_action", "isSweep": False, "symbol": "XYZ", "quantity": 10000.0, "price": 0.0, "amount": 0.0, "accountTypeFlag": "SnapTrade"},
        {"id": "s3", "date": "2026-06-29", "accountId": "A401K", "action": "SPLIT: TEST 2X ETF REVERSE SPLIT", "category": "corporate_action", "isSweep": False, "symbol": "53656TEST", "quantity": -100000.0, "price": 0.0, "amount": 0.0, "accountTypeFlag": "SnapTrade"},
        {"id": "s4", "date": "2026-07-01", "accountId": "A401K", "action": "SELL: TEST 2X ETF", "category": "trade_sell", "isSweep": False, "symbol": "XYZ", "quantity": -10000.0, "price": 25.00, "amount": 250000.0, "accountTypeFlag": "SnapTrade"},
        # Yesterday's buy of SOXX (sold intraday today 12/29 before settling into /transactions!)
        {"id": "s5", "date": "2026-12-28", "accountId": "A401K", "action": "BUY: SOXX", "category": "trade_buy", "isSweep": False, "symbol": "SOXX", "quantity": 4000.0, "price": 125.0, "amount": -500000.0, "accountTypeFlag": "SnapTrade"},
    ]
    # Simulate v2-corrupted pre-split history (+500k double-counted CD on 2026-01-01 & 2026-06-28)
    vault2["balanceHistory"] = [
        {"date": "2026-01-01", "accountId": "A401K", "balance": 700000.0, "source": "snaptrade_api", "splitAdjusted": True, "splitRepairVersion": 2},
        {"date": "2026-06-28", "accountId": "A401K", "balance": 1000000.0, "source": "snaptrade_api", "splitAdjusted": True, "splitRepairVersion": 2},
        {"date": "2026-06-29", "accountId": "A401K", "balance": 500000.0, "source": "snaptrade_api"},
        {"date": "2026-07-01", "accountId": "A401K", "balance": 500000.0, "source": "snaptrade_api"},
    ]
    rep3 = repair_snaptrade_vault_anomalies(vault2)
    self.assertEqual(rep3["balancePointsFixed"], 2)
    by_d2 = {pt["date"]: pt for pt in vault2["balanceHistory"]}
    self.assertAlmostEqual(by_d2["2026-01-01"]["balance"], 200000.0, places=2)
    self.assertAlmostEqual(by_d2["2026-06-28"]["balance"], 500000.0, places=2)
    self.assertEqual(by_d2["2026-01-01"]["splitRepairVersion"], 4)
    self.assertEqual(repair_snaptrade_vault_anomalies(vault2)["balancePointsFixed"], 0)

  def test_bofa_citi_csv_parsers_and_snaptrade_banking_repair(self) -> None:
    # 1. Native Bank of America Checking CSV (with BofA summary header + Running Bal.)
    bofa_bank_csv = (
        "Description,,Summary Amt.\n"
        "Beginning balance as of 01/01/2026,,\"10,000.00\"\n"
        "Total credits,,\"4,500.00\"\n"
        "\n"
        "Date,Description,Amount,Running Bal.\n"
        "01/01/2026,Beginning balance as of 01/01/2026,,\"10,000.00\"\n"
        "01/15/2026,ACME CORP DES:PAYROLL DIRECT DEP,\"4,500.00\",\"14,500.00\"\n"
        "01/18/2026,TRADER JOES #142,\"-142.50\",\"14,357.50\"\n"
        "01/20/2026,ONLINE BANKING PAYMENT TO CRD 6618,\"-800.00\",\"13,557.50\"\n"
        "01/31/2026,INTEREST EARNED,\"12.30\",\"13,569.80\"\n"
    ).encode("utf-8")

    # 2. Native Bank of America Credit Card CSV
    bofa_card_csv = (
        "Posted Date,Reference Number,Payee,Address,Amount\n"
        "01/10/2026,111111,STARBUCKS STORE 123,SEATTLE WA,-6.75\n"
        "01/12/2026,222222,DELTA AIRLINES,ATLANTA GA,250.00\n"
        "01/20/2026,333333,PAYMENT - THANK YOU,,800.00\n"
    ).encode("utf-8")

    # 3. Native Citi Credit Card CSV
    citi_csv = (
        "Status,Date,Description,Debit,Credit,Member Name\n"
        "Cleared,01/14/2026,WHOLE FOODS MARKET,95.40,,JANE DOE\n"
        "Cleared,01/16/2026,ONLINE PAYMENT THANK YOU,,-500.00,JANE DOE\n"
        "Cleared,01/19/2026,AIRLINE REFUND,,-120.00,JANE DOE\n"
    ).encode("utf-8")

    vault = empty_vault()
    vault["accounts"] = {
        "ST_BOFA_CHK": {
            "id": "ST_BOFA_CHK", "snapTradeId": "u1", "name": "Adv Plus Banking- 5753",
            "last4": "5753", "maskedNumber": "•••5753", "type": "Cash & Banking",
            "taxBucket": "cash", "institution": "Bank of America", "currentValue": 13569.80,
        },
        "ST_BOFA_CC": {
            "id": "ST_BOFA_CC", "snapTradeId": "u2", "name": "Customized Cash Rewards Visa - 6618",
            "last4": "6618", "maskedNumber": "•••6618", "type": "Credit Card",
            "taxBucket": "liability", "institution": "Bank of America", "currentValue": -400.0,
        },
        "ST_CITI_CC": {
            "id": "ST_CITI_CC", "snapTradeId": "u3", "name": "XXXXXXXXXXXX0830",
            "last4": "0830", "maskedNumber": "•••0830", "type": "Account",
            "taxBucket": "other", "institution": "Citi", "currentValue": -250.0,
        },
    }
    # Legacy SnapTrade Citi rows that should auto-repair cleanly
    vault["transactions"] = [
        {"id": "st_c1", "date": "2026-01-05", "accountId": "ST_CITI_CC", "action": "CREDIT_TRANSACTION: TARGET STORE", "category": "other", "isSweep": False, "symbol": "", "quantity": 0.0, "price": 0.0, "amount": -54.20, "accountTypeFlag": "SnapTrade"},
        {"id": "st_c2", "date": "2026-01-06", "accountId": "ST_CITI_CC", "action": "CREDIT_TRANSACTION: AIRLINE CREDIT", "category": "other", "isSweep": False, "symbol": "", "quantity": 0.0, "price": 0.0, "amount": 85.00, "accountTypeFlag": "SnapTrade"},
        {"id": "st_c3", "date": "2026-01-07", "accountId": "ST_BOFA_CHK", "action": "DIVIDEND_AND_INTEREST: Interest Payment", "category": "other", "isSweep": False, "symbol": "", "quantity": 0.0, "price": 0.0, "amount": 42.10, "accountTypeFlag": "SnapTrade"},
    ]

    rep = repair_snaptrade_vault_anomalies(vault)
    self.assertGreaterEqual(rep["bankingFixed"], 4)
    self.assertEqual(vault["accounts"]["ST_CITI_CC"]["taxBucket"], "liability")
    self.assertEqual(vault["accounts"]["ST_CITI_CC"]["type"], "Credit Card")
    by_id = {t["id"]: t for t in vault["transactions"]}
    self.assertEqual(by_id["st_c1"]["category"], "spending")
    self.assertEqual(by_id["st_c2"]["category"], "refund")
    self.assertEqual(by_id["st_c3"]["category"], "interest")
    self.assertEqual(repair_snaptrade_vault_anomalies(vault)["bankingFixed"], 0)

    # Import all 3 native CSVs & verify linking + classification
    p1 = parse_fidelity_file("stmt_5753.csv", bofa_bank_csv)
    self.assertEqual(p1["kind"], "bofa_bank_csv")
    s1 = merge_parsed_into_vault(vault, p1)
    self.assertEqual(s1["accountsLinked"], 1)
    self.assertEqual(s1["added"], 4)
    self.assertTrue(any(pt["accountId"] == "ST_BOFA_CHK" and pt["date"] == "2026-01-31" for pt in vault["balanceHistory"]))

    p2 = parse_fidelity_file("currentTransaction.csv", bofa_card_csv)
    self.assertEqual(p2["kind"], "bofa_card_csv")
    s2 = merge_parsed_into_vault(vault, p2)
    self.assertEqual(s2["accountsLinked"], 1)
    self.assertEqual(s2["added"], 3)

    p3 = parse_fidelity_file("Citi_0830.csv", citi_csv)
    self.assertEqual(p3["kind"], "citi_csv")
    s3 = merge_parsed_into_vault(vault, p3)
    self.assertEqual(s3["accountsLinked"], 1)
    self.assertEqual(s3["added"], 3)

    # Verify normalized categories on imported rows
    bofa_cats = {t["action"]: t["category"] for t in vault["transactions"] if t["accountId"] in ("ST_BOFA_CHK", "ST_BOFA_CC")}
    self.assertEqual(bofa_cats["ONLINE BANKING PAYMENT TO CRD 6618"], "transfer_out")
    self.assertEqual(bofa_cats["PAYMENT - THANK YOU"], "transfer_in")
    self.assertEqual(bofa_cats["STARBUCKS STORE 123"], "spending")
    self.assertEqual(bofa_cats["DELTA AIRLINES"], "refund")
    self.assertEqual(bofa_cats["INTEREST EARNED"], "interest")
    citi_cats = {t["action"]: (t["category"], t["amount"]) for t in vault["transactions"] if t["accountId"] == "ST_CITI_CC"}
    self.assertEqual(citi_cats["WHOLE FOODS MARKET"], ("spending", -95.4))
    self.assertEqual(citi_cats["ONLINE PAYMENT THANK YOU"], ("transfer_in", 500.0))
    self.assertEqual(citi_cats["AIRLINE REFUND"], ("refund", 120.0))

  def test_intraday_sold_par_cd_and_unsettled_spaxx_reconciliation(self) -> None:
    # 1. Par-quoted CD sold intraday (absent from positions, BUY unclosed in transactions):
    #    must still ramp down to last_bh_date AND self-heal legacy flat over-subtractions!
    vault = empty_vault()
    vault["accounts"]["IRA2"] = {
        "id": "IRA2", "snapTradeId": "u2", "name": "Sample IRA", "type": "Traditional IRA",
        "taxBucket": "tax_deferred", "institution": "Fidelity", "currentValue": 500000.0, "asOf": "2026-12-22",
    }
    vault["positions"] = []  # CD sold intraday; no longer in positions
    vault["transactions"] = [
        {"id": "cd_b1", "date": "2026-08-20", "accountId": "IRA2", "action": "BUY: CD", "category": "trade_buy", "isSweep": False, "symbol": "46661TEST", "quantity": 400000.0, "price": 1.0, "parQuoted": True, "amount": -400000.0, "accountTypeFlag": "SnapTrade"},
    ]
    # 4-day ramp 2026-08-20 -> 2026-08-24:
    # - 2026-08-20 (day 0): true $500k, excess = 400k * 99 = 39.6M (already parAdjusted accurately)
    # - 2026-08-21 (day 1): true $500k, true excess = 29.7M; simulate old flat-excess bug (subtracted 39.6M -> -9.4M!)
    # - 2026-08-23 (day 3): true $500k, raw SnapTrade = 500k + 9.9M = 10.4M (unadjusted!)
    # - 2026-08-24 (day 4): terminal snapshot = $500k
    vault["balanceHistory"] = [
        {"date": "2026-08-20", "accountId": "IRA2", "balance": 500000.0, "source": "snaptrade_api", "parAdjusted": True},
        {"date": "2026-08-21", "accountId": "IRA2", "balance": -9400000.0, "source": "snaptrade_api", "parAdjusted": True},
        {"date": "2026-08-23", "accountId": "IRA2", "balance": 10400000.0, "source": "snaptrade_api"},
        {"date": "2026-08-24", "accountId": "IRA2", "balance": 500000.0, "cash": 0.01, "source": "snaptrade_api"},
    ]
    rep1 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep1["balancePointsFixed"], 2)
    by_d = {pt["date"]: pt["balance"] for pt in vault["balanceHistory"]}
    self.assertAlmostEqual(by_d["2026-08-20"], 500000.0, places=2)
    self.assertAlmostEqual(by_d["2026-08-21"], 500000.0, places=2)
    self.assertAlmostEqual(by_d["2026-08-23"], 500000.0, places=2)
    # 2nd pass must be 100% idempotent
    self.assertEqual(repair_snaptrade_vault_anomalies(vault)["balancePointsFixed"], 0)

    # 2. Unsettled T+1 SPAXX double-count reconciliation during SnapTrade sync:
    from py.snaptrade_client import fetch_and_normalize_snaptrade

    class FakeUnsettledClient:
      def list_authorizations(self, uid, usec):
        return [{"id": "c1", "brokerage": {"name": "Fidelity"}}]
      def list_accounts(self, uid, usec):
        return [{"id": "a1", "connection_id": "c1", "kind": "investment", "display_name": "Savings", "institution_account_id": "Z55555555", "net_value": {"amount": "126000.00"}}]
      def get_account_balances(self, aid, uid, usec):
        return {"net_value": {"amount": "125845.51"}, "cash": [{"currency": "USD", "amount": "26112.64"}]}
      def get_account_positions(self, aid, uid, usec):
        return [
            {"instrument": {"kind": "mutualfund", "symbol": "SPAXX", "description": "MONEY MARKET"}, "units": "126112.64", "price": "1.00", "cash_equivalent": True},
            {"instrument": {"kind": "etf", "symbol": "VOO", "description": "VANGUARD S&P 500"}, "units": "200", "price": "498.6644", "cost_basis": "498.6644", "cash_equivalent": False},
        ]
      def get_account_balance_history(self, aid, uid, usec):
        return []
      def get_account_orders(self, aid, uid, usec):
        return []
      def get_account_transactions(self, aid, uid, usec):
        return []

    synced = fetch_and_normalize_snaptrade(FakeUnsettledClient())
    acct = synced["accounts"]["Z55555555"]
    self.assertAlmostEqual(acct["currentValue"], 125845.51, places=2)
    self.assertAlmostEqual(acct["cashValue"], 26112.63, places=2)
    spaxx_pos = next(p for p in synced["positions"] if p["symbol"] == "SPAXX")
    self.assertAlmostEqual(spaxx_pos["currentValue"], 26112.63, places=2)

  def test_snaptrade_todays_change_eod_backfill_and_price_snapshots(self) -> None:
    import datetime as dt
    from py.snaptrade_client import fetch_and_normalize_snaptrade

    today = dt.date.today()
    yesterday = (today - dt.timedelta(days=1)).isoformat()
    two_days_ago = (today - dt.timedelta(days=2)).isoformat()

    # 1. Nightly EOD sync_status.balances (previous local day) preserves prior close even when
    #    /balanceHistory skipped yesterday, giving exact account dayGain!
    class FakeEodClient:
      def list_authorizations(self, uid, usec):
        return [{"id": "c1", "brokerage": {"name": "Fidelity"}}]
      def list_accounts(self, uid, usec):
        return [{
            "id": "a1",
            "connection_id": "c1",
            "kind": "investment",
            "display_name": "Core IRA",
            "institution_account_id": "Z66666666",
            "net_value": {"amount": "100000.00"},
            "sync_status": {"balances": f"{yesterday}T18:00:00"},
        }]
      def get_account_balances(self, aid, uid, usec):
        return {"net_value": {"amount": "101250.50"}, "cash": [{"currency": "USD", "amount": "1250.50"}]}
      def get_account_positions(self, aid, uid, usec):
        return [
            {"instrument": {"kind": "etf", "symbol": "VOO", "description": "VANGUARD S&P 500"}, "units": "200", "price": "500.00", "cost_basis": "450.00", "cash_equivalent": False},
        ]
      def get_account_balance_history(self, aid, uid, usec):
        return [
            {"date": today.isoformat(), "total_value": "100000.00"},
            {"date": two_days_ago, "total_value": "99000.00"},
        ]
      def get_account_orders(self, aid, uid, usec):
        return []
      def get_account_transactions(self, aid, uid, usec):
        return []

    synced = fetch_and_normalize_snaptrade(FakeEodClient())
    acct = synced["accounts"]["Z66666666"]
    self.assertAlmostEqual(acct["dayGain"], 1250.50, places=2)
    self.assertEqual(acct["dayPrevDate"], yesterday)
    self.assertEqual(acct["dayGainSource"], "balance_history")

    # 2. repair_snaptrade_vault_anomalies idempotently backfills dayGain on legacy 0.0 vaults
    legacy_vault = empty_vault()
    legacy_vault["accounts"]["ACC1"] = {
        "id": "ACC1", "snapTradeId": "st1", "name": "Legacy IRA", "type": "Traditional IRA",
        "taxBucket": "tax_deferred", "institution": "Fidelity",
        "currentValue": 52000.0, "dayGain": 0.0, "asOf": today.isoformat(),
    }
    legacy_vault["balanceHistory"] = [
        {"date": yesterday, "accountId": "ACC1", "balance": 50000.0, "source": "snaptrade_api"},
        {"date": today.isoformat(), "accountId": "ACC1", "balance": 52000.0, "source": "snaptrade_api"},
    ]
    rep1 = repair_snaptrade_vault_anomalies(legacy_vault)
    self.assertEqual(rep1["dayGainsFixed"], 1)
    self.assertAlmostEqual(legacy_vault["accounts"]["ACC1"]["dayGain"], 2000.0, places=2)
    self.assertEqual(legacy_vault["accounts"]["ACC1"]["dayPrevDate"], yesterday)
    # 2nd pass is strictly idempotent
    self.assertEqual(repair_snaptrade_vault_anomalies(legacy_vault)["dayGainsFixed"], 0)

    # 3. Cross-day priceSnapshots populate per-position dayGain & dayGainPct on next-day sync
    v = empty_vault()
    v["positions"] = [{
        "accountId": "Z66666666", "accountName": "Core IRA", "symbol": "VOO",
        "quantity": 200.0, "lastPrice": 495.0, "currentValue": 99000.0,
        "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": yesterday,
    }]
    merge_parsed_into_vault(v, synced)
    voo = next(p for p in v["positions"] if p["symbol"] == "VOO")
    self.assertAlmostEqual(voo["lastPriceChange"], 5.0, places=4)
    self.assertAlmostEqual(voo["dayGain"], 1000.0, places=2)
    self.assertAlmostEqual(voo["dayGainPct"], 1.11, places=2)  # +$1000 / $90,000 costBasis

  def test_market_quotes_enricher_and_refresh_endpoint(self) -> None:
    from py.market_quotes import _parse_yahoo_chart_quote, enrich_positions_with_quotes, is_quotable_position

    # 1. Eligible ticker filtering (skips core cash, FDIC sweeps, bond CUSIPs, options)
    self.assertTrue(is_quotable_position({"symbol": "YINN", "isCoreCash": False}))
    self.assertTrue(is_quotable_position({"symbol": "BRK.B", "isCoreCash": False}))
    self.assertFalse(is_quotable_position({"symbol": "SPAXX", "isCoreCash": True}))
    self.assertFalse(is_quotable_position({"symbol": "FDIC99367", "isCoreCash": False}))
    self.assertFalse(is_quotable_position({"symbol": "46661FJ34", "isCoreCash": False}))

    # 2. Yahoo v8 chart parser extracts prior trading day close (bars[-2]) accurately
    sample_yahoo = {
        "chart": {
            "result": [{
                "meta": {"regularMarketPrice": 19.295, "chartPreviousClose": 17.72},
                "timestamp": [1797604200, 1797863400, 1797949800],  # 3 distinct UTC trading days
                "indicators": {"quote": [{"close": [18.30, 18.78, 19.295]}]},
            }]
        }
    }
    q = _parse_yahoo_chart_quote("YINN", sample_yahoo)
    self.assertIsNotNone(q)
    assert q is not None
    self.assertAlmostEqual(q["prevClose"], 18.78, places=4)
    self.assertAlmostEqual(q["price"], 19.295, places=4)
    self.assertAlmostEqual(q["change"], 0.515, places=4)
    self.assertAlmostEqual(q["changePct"], 2.74, places=2)

    # 2b. Yahoo v8 1d/5m intraday payload uses meta.previousClose accurately (even if 5d/1d yesterday bar is None!)
    sample_yahoo_1d = {
        "chart": {
            "result": [{
                "meta": {
                    "regularMarketPrice": 38.58,
                    "regularMarketTime": 1798054011,
                    "previousClose": 38.15,
                    "chartPreviousClose": 38.15,
                },
                "timestamp": [1798053900],
                "indicators": {"quote": [{"close": [38.58]}]},
            }]
        }
    }
    q_1d = _parse_yahoo_chart_quote("SOXL", sample_yahoo_1d)
    assert q_1d is not None
    self.assertAlmostEqual(q_1d["prevClose"], 38.15, places=4)
    self.assertAlmostEqual(q_1d["change"], 0.43, places=4)
    self.assertAlmostEqual(q_1d["changePct"], 1.13, places=2)

    # 3. Position enrichment computes Today's P&L vs holdings costBasis (NOT ticker price %)
    #    and uses intraday buy fill prices for shares bought today!
    positions = [
        # Overnight holding bought long ago at higher cost ($25.00 avg -> $25,000 costBasis):
        # Today's P&L = 1000 * (19.295 - 18.78) = +$515.00; Day Return % vs cost = 515 / 25000 = +2.06% (NOT +2.74%!)
        {"accountId": "A1", "symbol": "YINN", "quantity": 1000.0, "lastPrice": 18.78, "costBasis": 25000.0, "currentValue": 18780.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False},
        # Bought entirely TODAY @ $38.15 (while prevClose was $44.24, live=$37.83):
        # Today's P&L = 100 * (37.83 - 38.15) = -$32.00; Day Return % vs cost = -32 / 3815 = -0.84% (NOT -14.49%!)
        {"accountId": "A1", "symbol": "SOXL", "quantity": 100.0, "lastPrice": 37.83, "costBasis": 3815.0, "currentValue": 3783.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False},
        # Broker-reported CSV position must stay untouched
        {"accountId": "A2", "symbol": "VTI", "quantity": 50.0, "lastPrice": 300.0, "costBasis": 12000.0, "currentValue": 15000.0, "dayGain": 125.0, "dayGainPct": 1.04, "dayGainSource": "broker", "isCoreCash": False},
        {"accountId": "A1", "symbol": "SPAXX", "quantity": 5000.0, "lastPrice": 1.0, "costBasis": 5000.0, "currentValue": 5000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": True},
    ]
    q_soxl = {"symbol": "SOXL", "price": 37.83, "prevClose": 44.24, "change": -6.41, "changePct": -14.49, "tradeDate": q["tradeDate"]}
    today_orders = [{
        "accountId": "A1", "symbol": "SOXL", "action": "BUY", "status": "EXECUTED",
        "filledQuantity": 100.0, "executionPrice": 38.15, "timePlaced": f"{q['tradeDate']}T00:00:00Z",
    }]
    fake_fetcher = lambda syms: {"YINN": q, "SOXL": q_soxl}
    upd = enrich_positions_with_quotes(positions, orders=today_orders, fetcher=fake_fetcher)
    self.assertEqual(upd, 2)
    self.assertAlmostEqual(positions[0]["dayGain"], 515.0, places=2)
    self.assertAlmostEqual(positions[0]["dayGainPct"], 2.06, places=2)  # 515 / 25000 = +2.06% vs cost
    self.assertAlmostEqual(positions[0]["currentValue"], 18780.0, places=2)  # brokerage balance untouched
    self.assertAlmostEqual(positions[1]["dayGain"], -32.0, places=2)  # intraday buy P&L, not -641!
    self.assertAlmostEqual(positions[1]["dayGainPct"], -0.84, places=2)  # -32 / 3815 = -0.84% vs cost
    self.assertAlmostEqual(positions[1]["todayBuyQty"], 100.0, places=4)
    self.assertAlmostEqual(positions[2]["dayGain"], 125.0, places=2)  # broker CSV untouched

    # 4. POST /api/quotes/refresh updates vault positions atomically and bumps revision
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      vpath = tmp / "vault.json"
      v = empty_vault()
      v["accounts"]["A1"] = {"id": "A1", "name": "IRA", "type": "Traditional IRA", "taxBucket": "tax_deferred", "institution": "Fidelity", "currentValue": 22563.0, "asOf": q["tradeDate"]}
      v["positions"] = [
          dict(positions[0], dayGain=0.0, dayGainPct=0.0, dayGainSource=""),
          dict(positions[1], dayGain=0.0, dayGainPct=0.0, dayGainSource=""),
      ]
      v["orders"] = today_orders
      vpath.write_text(json.dumps(v), encoding="utf-8")
      srv = create_server(
          host="127.0.0.1", port=0, html_path=tmp / "idx.html", vault_path=vpath,
          imports_dir=tmp / "imp", archive_dir=tmp / "arch",
          snaptrade_config_path=tmp / "st.json", quote_fetcher=fake_fetcher,
      )
      port = srv.server_address[1]
      t = threading.Thread(target=srv.serve_forever, daemon=True)
      t.start()
      try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/quotes/refresh",
            data=b"{}",
            headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
          body = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(body["ok"])
        self.assertEqual(body["updated"], 2)
        by_sym = {p["symbol"]: p for p in body["vault"]["positions"]}
        self.assertAlmostEqual(by_sym["YINN"]["dayGainPct"], 2.06, places=2)
        self.assertAlmostEqual(by_sym["YINN"]["dayGain"], 515.0, places=2)
        self.assertAlmostEqual(by_sym["SOXL"]["dayGainPct"], -0.84, places=2)
        self.assertAlmostEqual(by_sym["SOXL"]["dayGain"], -32.0, places=2)
      finally:
        srv.shutdown()
        srv.server_close()

  def test_snaptrade_timeout_retries_partial_isolation_and_autosync_recovery(self) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from py.snaptrade_client import SnapTradeClient, SnapTradeManager, fetch_and_normalize_snaptrade

    # 1. Mock server: first 1 call to /accounts/all stalls past read timeout (0.25s),
    #    then succeeds; acct-bad fails both balances & positions with 504 while acct-good succeeds.
    state = {"all_calls": 0, "fail_all_until": 1}

    class FlakySnapTrade(BaseHTTPRequestHandler):
      def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

      def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/accounts/all"):
          state["all_calls"] += 1
          if state["all_calls"] <= state["fail_all_until"]:
            time.sleep(0.35)  # Trigger socket read timeout (client timeout=0.15s)
          payload = {
              "results": [
                  {"kind": "investment", "id": "acct-good", "display_name": "Good IRA", "institution_account_id": "Z11111111", "status": "open", "net_value": {"amount": "10000.00"}},
                  {"kind": "investment", "id": "acct-bad", "display_name": "Slow IRA", "institution_account_id": "Z22222222", "status": "open", "net_value": {"amount": "5000.00"}},
              ]
          }
        elif self.path.startswith("/accounts/acct-good/balances/v2"):
          payload = {"net_value": {"amount": "10000.00"}, "cash": [{"currency": "USD", "amount": "10000.00"}]}
        elif self.path.startswith("/accounts/acct-good/positions/all"):
          payload = {"results": []}
        elif self.path.startswith("/accounts/acct-bad/balances/v2") or self.path.startswith("/accounts/acct-bad/positions/all"):
          self.send_response(504)
          self.end_headers()
          self.wfile.write(b'{"detail":"upstream brokerage timeout"}')
          return
        elif self.path.startswith("/authorizations"):
          payload = [{"id": "c1", "brokerage": {"name": "Fidelity"}}]
        else:
          payload = {"results": [], "data": [], "history": []}
        raw = json.dumps(payload).encode("utf-8")
        try:
          self.send_response(200)
          self.send_header("Content-Type", "application/json")
          self.send_header("Content-Length", str(len(raw)))
          self.end_headers()
          self.wfile.write(raw)
        except OSError:
          pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), FlakySnapTrade)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
      # (a) Client retries read timeout automatically and succeeds on 2nd attempt;
      #     acct-bad is isolated (skipped so prior data isn't clobbered) while acct-good syncs cleanly!
      cli = SnapTradeClient("CID", "CKEY", base_url=f"http://127.0.0.1:{port}", timeout=0.15, max_retries=2, retry_backoff_sec=0.02)
      parsed = fetch_and_normalize_snaptrade(cli, enrich_quotes=False)
      self.assertGreaterEqual(state["all_calls"], 2)
      self.assertIn("Z11111111", parsed["accounts"])
      self.assertNotIn("Z22222222", parsed["accounts"])  # isolated, never zeroed out!
      self.assertTrue(any("Slow IRA" in w for w in parsed["warnings"]))

      # (b) Auto-sync scheduler recovers automatically after a full sync timeout instead of going dead!
      with tempfile.TemporaryDirectory() as td:
        cfg_path = Path(td) / "st.json"
        synced_runs: list[int] = []
        mgr = SnapTradeManager(
            config_path=cfg_path,
            on_synced=lambda p: (synced_runs.append(len(p["accounts"])) or {"added": 1}, len(synced_runs)),
            base_url=f"http://127.0.0.1:{port}",
            auto_sync_poll_sec=0.08,
            retry_schedule_sec=(1, 2),
        )
        # Override _build_client with short timeout so failure happens fast in test
        mgr._build_client = lambda cid, ckey, mode: SnapTradeClient(cid, ckey, auth_mode=mode, base_url=f"http://127.0.0.1:{port}", timeout=0.12, max_retries=0, retry_backoff_sec=0.01)  # type: ignore[method-assign]
        state["all_calls"] = 0
        state["fail_all_until"] = 0
        mgr.configure_and_register(client_id="CID", consumer_key="CKEY", auto_sync_minutes=60)
        # Force the next sync attempt to time out completely, then recover on the automatic retry!
        state["all_calls"] = 0
        state["fail_all_until"] = 1
        mgr.start_auto_sync()
        try:
          with self.assertRaises(Exception):
            mgr.sync_now()
          st_fail = mgr.public_status()
          self.assertEqual(st_fail["autoSyncMinutes"], 60)
          self.assertEqual(st_fail["consecutiveFailures"], 1)
          self.assertIsNotNone(st_fail["lastSyncError"])
          self.assertIsNotNone(st_fail["nextAutoSyncAt"])
          # Wait up to 3s for auto-sync scheduler's 1s recovery retry to succeed automatically!
          deadline = time.time() + 3.5
          while time.time() < deadline and not synced_runs:
            time.sleep(0.1)
          self.assertGreaterEqual(len(synced_runs), 1, "Auto-sync did not automatically recover after timeout")
          st_ok = mgr.public_status()
          self.assertIsNone(st_ok["lastSyncError"])
          self.assertEqual(st_ok["consecutiveFailures"], 0)
          self.assertEqual(st_ok["autoSyncMinutes"], 60)
        finally:
          mgr.stop_auto_sync()
    finally:
      srv.shutdown()
      srv.server_close()

  def test_dual_market_hours_autosync_intervals_and_holidays(self) -> None:
    import datetime as dt
    from zoneinfo import ZoneInfo
    from py.snaptrade_client import SnapTradeManager, is_us_market_open, next_us_market_open_ts

    et = ZoneInfo("America/New_York")
    # Regular weekday trading hours (Tue Dec 22, 2026)
    t_open = dt.datetime(2026, 12, 22, 10, 30, tzinfo=et).timestamp()
    t_pre = dt.datetime(2026, 12, 22, 9, 29, tzinfo=et).timestamp()
    t_after = dt.datetime(2026, 12, 22, 16, 0, tzinfo=et).timestamp()
    t_sat = dt.datetime(2026, 12, 26, 11, 0, tzinfo=et).timestamp()
    t_xmas = dt.datetime(2026, 12, 25, 11, 0, tzinfo=et).timestamp()  # Friday Christmas
    t_good_fri = dt.datetime(2026, 4, 3, 11, 0, tzinfo=et).timestamp()  # 2026 Good Friday

    self.assertTrue(is_us_market_open(t_open))
    self.assertFalse(is_us_market_open(t_pre))
    self.assertFalse(is_us_market_open(t_after))
    self.assertFalse(is_us_market_open(t_sat))
    self.assertFalse(is_us_market_open(t_xmas))
    self.assertFalse(is_us_market_open(t_good_fri))

    # Next open from Friday Christmas 11:00 AM ET skips weekend to Monday Dec 28, 9:30 AM ET
    nxt_from_xmas = dt.datetime.fromtimestamp(next_us_market_open_ts(t_xmas), tz=et)
    self.assertEqual((nxt_from_xmas.year, nxt_from_xmas.month, nxt_from_xmas.day, nxt_from_xmas.hour, nxt_from_xmas.minute), (2026, 12, 28, 9, 30))

    # Dual auto-sync config + legacy config migration + opening-bell clamping
    with tempfile.TemporaryDirectory() as td:
      cfg_path = Path(td) / "st.json"
      # Seed legacy config with only autoSyncMinutes=60 (no open/closed fields)
      cfg_path.write_text(json.dumps({
          "authMode": "personal", "clientId": "CID", "consumerKey": "CKEY",
          "verified": True, "autoSyncMinutes": 60,
      }), encoding="utf-8")

      now_box = [t_open]
      mgr = SnapTradeManager(config_path=cfg_path, on_synced=lambda p: ({}, 1), clock=lambda: now_box[0])
      st_mig = mgr.public_status()
      self.assertEqual(st_mig["autoSyncMarketOpenMinutes"], 60)
      self.assertEqual(st_mig["autoSyncMarketClosedMinutes"], 60)

      # Set Market Open = 5m, Market Closed = 120m (2h)
      st_open5 = mgr.configure_and_register(auto_sync_market_open_minutes=5, auto_sync_market_closed_minutes=120)
      self.assertTrue(st_open5["usMarketOpen"])
      self.assertEqual(st_open5["autoSyncMinutes"], 5)
      self.assertEqual(st_open5["autoSyncMarketOpenMinutes"], 5)
      self.assertEqual(st_open5["autoSyncMarketClosedMinutes"], 120)
      next_dt_open5 = dt.datetime.fromisoformat(st_open5["nextAutoSyncAt"].replace("Z", "+00:00"))
      self.assertAlmostEqual(next_dt_open5.timestamp() - t_open, 5 * 60, delta=2.0)

      # Set Market Open = 15m, Market Closed = 120m (2h)
      st_open = mgr.configure_and_register(auto_sync_market_open_minutes=15, auto_sync_market_closed_minutes=120)
      self.assertTrue(st_open["usMarketOpen"])
      self.assertEqual(st_open["autoSyncMinutes"], 15)
      self.assertEqual(st_open["autoSyncMarketOpenMinutes"], 15)
      self.assertEqual(st_open["autoSyncMarketClosedMinutes"], 120)
      next_dt_open = dt.datetime.fromisoformat(st_open["nextAutoSyncAt"].replace("Z", "+00:00"))
      self.assertAlmostEqual(next_dt_open.timestamp() - t_open, 15 * 60, delta=2.0)

      # Advance clock to 6:00 PM ET (Market Closed) -> uses 120m (2h) interval!
      t_eve = dt.datetime(2026, 12, 22, 18, 0, tzinfo=et).timestamp()
      now_box[0] = t_eve
      st_closed = mgr.configure_and_register(auto_sync_market_closed_minutes=120)
      self.assertFalse(st_closed["usMarketOpen"])
      self.assertEqual(st_closed["autoSyncMinutes"], 120)
      next_dt_closed = dt.datetime.fromisoformat(st_closed["nextAutoSyncAt"].replace("Z", "+00:00"))
      self.assertAlmostEqual(next_dt_closed.timestamp() - t_eve, 120 * 60, delta=2.0)

      # Pre-market 8:00 AM ET with Closed = Manual (0) & Open = 30m -> wakes at 9:30 AM ET open!
      t_8am = dt.datetime(2026, 12, 23, 8, 0, tzinfo=et).timestamp()
      now_box[0] = t_8am
      st_pre = mgr.configure_and_register(auto_sync_market_open_minutes=30, auto_sync_market_closed_minutes=0)
      self.assertFalse(st_pre["usMarketOpen"])
      self.assertEqual(st_pre["autoSyncMinutes"], 0)
      next_dt_pre = dt.datetime.fromisoformat(st_pre["nextAutoSyncAt"].replace("Z", "+00:00")).astimezone(et)
      self.assertEqual((next_dt_pre.day, next_dt_pre.hour, next_dt_pre.minute), (23, 9, 30))

  def test_snaptrade_yesterday_fallback_future_date_guard_and_live_snapshot_priority(self) -> None:
    import datetime as dt
    from py.snaptrade_client import fetch_and_normalize_snaptrade

    today = dt.date.today()
    tomorrow = (today + dt.timedelta(days=1)).isoformat()
    yesterday = (today - dt.timedelta(days=1)).isoformat()
    two_days_ago = (today - dt.timedelta(days=2)).isoformat()

    # 1. Even when sync_status.balances already moved to today (no < snap_date EOD timestamp),
    #    /balanceHistory [tomorrow, today, two_days_ago] must:
    #      - drop future UTC date `tomorrow`
    #      - map `today`'s /balanceHistory EOD close onto `yesterday` (no Dec 20 -> Dec 22 gap!)
    class FakeUtcSkipClient:
      def list_authorizations(self, uid, usec):
        return [{"id": "c1", "brokerage": {"name": "Fidelity"}}]
      def list_accounts(self, uid, usec):
        return [{
            "id": "a1",
            "connection_id": "c1",
            "kind": "investment",
            "display_name": "Main IRA",
            "institution_account_id": "Z77777777",
            "net_value": {"amount": "105000.00"},
            "sync_status": {"balances": f"{today.isoformat()}T15:00:00"},
        }]
      def get_account_balances(self, aid, uid, usec):
        return {"net_value": {"amount": "106500.00"}, "cash": [{"currency": "USD", "amount": "6500.00"}]}
      def get_account_positions(self, aid, uid, usec):
        return [{"instrument": {"kind": "etf", "symbol": "VOO", "description": "VOO"}, "units": "200", "price": "500.00", "cost_basis": "480.00", "cash_equivalent": False}]
      def get_account_balance_history(self, aid, uid, usec):
        return [
            {"date": tomorrow, "total_value": "106500.00"},       # bogus future UTC date -> must be dropped
            {"date": today.isoformat(), "total_value": "105000.00"},  # yesterday's EOD stamped on today -> map to yesterday!
            {"date": two_days_ago, "total_value": "104000.00"},
        ]
      def get_account_orders(self, aid, uid, usec):
        return []
      def get_account_transactions(self, aid, uid, usec):
        return []

    parsed = fetch_and_normalize_snaptrade(FakeUtcSkipClient(), enrich_quotes=False)
    by_d = {pt["date"]: pt for pt in parsed["balanceHistory"]}
    self.assertNotIn(tomorrow, by_d)
    self.assertIn(yesterday, by_d)
    self.assertAlmostEqual(by_d[yesterday]["balance"], 105000.0, places=2)
    self.assertTrue(by_d[yesterday].get("eodFallback"))
    self.assertAlmostEqual(by_d[today.isoformat()]["balance"], 106500.0, places=2)
    self.assertAlmostEqual(parsed["accounts"]["Z77777777"]["dayGain"], 1500.0, places=2)

    # 2. Existing live cash-backed yesterday snapshot in vault must NOT be overwritten by weaker eodFallback
    v = empty_vault()
    v["accounts"]["Z77777777"] = {
        "id": "Z77777777", "name": "Main IRA", "type": "Traditional IRA",
        "taxBucket": "tax_deferred", "institution": "Fidelity",
        "currentValue": 105200.0, "asOf": yesterday,
    }
    v["balanceHistory"] = [
        {"date": two_days_ago, "accountId": "Z77777777", "balance": 104123.45, "cash": 500.0, "source": "snaptrade_api"},
        {"date": yesterday, "accountId": "Z77777777", "balance": 105200.0, "cash": 500.0, "source": "snaptrade_api"},
        {"date": tomorrow, "accountId": "Z77777777", "balance": 999999.0, "source": "snaptrade_api"},
    ]
    merge_parsed_into_vault(v, parsed)
    merged_by_d = {pt["date"]: pt["balance"] for pt in v["balanceHistory"]}
    self.assertAlmostEqual(merged_by_d[yesterday], 105200.0, places=2)     # preserved live yesterday snapshot!
    self.assertAlmostEqual(merged_by_d[two_days_ago], 104123.45, places=2)  # preserved live 2-days-ago snapshot!
    self.assertAlmostEqual(merged_by_d[today.isoformat()], 106500.0, places=2)

    # 3. Startup repair prunes any pre-existing bogus future UTC date points
    rep = repair_snaptrade_vault_anomalies(v)
    self.assertEqual(rep["balancePointsFixed"], 1)
    self.assertNotIn(tomorrow, {pt["date"] for pt in v["balanceHistory"]})

  def test_fed_benchmarks_scf_discovery_dfa_projection_and_server_refresh(self) -> None:
    import io
    import zipfile
    from py.fed_benchmarks import (
        FED_DFA_ZIP_URL,
        FED_SCF_INDEX_URL,
        FedBenchmarkManager,
        apply_dfa_projection,
        default_fed_benchmarks,
        discover_latest_scf_url,
        parse_dfa_zip,
        parse_scf_excel_zip,
    )

    # 1. Bundled 2025 SCF + 2026:Q3 DFA baseline is valid and strictly monotonic
    base = default_fed_benchmarks()
    self.assertEqual(base["scfYear"], 2025)
    self.assertEqual(base["dfaQuarter"], "2026:Q3")
    for mode in ("scfCohorts", "dfaCohorts"):
      pts = base[mode]["all"]["points"]
      for i in range(1, len(pts)):
        self.assertGreater(pts[i][1], pts[i - 1][1])

    # 2. Discover newest triennial SCF release link automatically (e.g. 2028 over 2025)
    fake_idx = (
        '<a href="/econres/files/scfp2022excel.zip">2022</a>'
        '<a href="/econres/files/scfp2025excel.zip">2025</a>'
        '<a href="/econres/files/scfp2028excel.zip">2028</a>'
    )
    found = discover_latest_scf_url(fake_idx)
    self.assertEqual(found, (2028, "https://www.federalreserve.gov/econres/files/scfp2028excel.zip"))

    # 3. Build synthetic SCF 2028 CSV ZIP + DFA 2028:Q4 ZIP and verify parsing & auto-upgrade
    scf_buf = io.BytesIO()
    with zipfile.ZipFile(scf_buf, "w") as zf:
      lines = ["WGT,NETWORTH,AGECL"]
      # 100 synthetic weighted households across AGECL 1..6 spanning negative to $80M
      vals = [-50000, -5000, 1000, 15000, 35000, 70000, 150000, 260000, 500000, 950000,
              1500000, 3000000, 6000000, 12000000, 20000000, 35000000, 80000000]
      for i, v in enumerate(vals):
        for agecl in range(1, 7):
          lines.append(f"{1300000 + i * 10000},{v * (0.6 + 0.15 * agecl):.0f},{agecl}")
      zf.writestr("SCFP2028.csv", "\n".join(lines) + "\n")
    scf_zip_bytes = scf_buf.getvalue()

    parsed_scf = parse_scf_excel_zip(scf_zip_bytes, 2028)
    self.assertIn("all", parsed_scf)
    self.assertIn("35_44", parsed_scf)
    self.assertGreater(parsed_scf["all"]["median"], 100000)

    dfa_buf = io.BytesIO()
    with zipfile.ZipFile(dfa_buf, "w") as zf:
      nw_csv = "\n".join([
          "Date,Category,Net worth,Household count",
          "2028:Q2,Bottom50,5000000,68000000",
          "2028:Q2,Next40,60000000,54000000",
          "2028:Q2,Next9,80000000,12200000",
          "2028:Q2,RemainingTop1,32000000,1220000",
          "2028:Q2,TopPt1,26000000,137000",
          "2028:Q4,Bottom50,5250000,68000000",
          "2028:Q4,Next40,66000000,54000000",
          "2028:Q4,Next9,92000000,12200000",
          "2028:Q4,RemainingTop1,38400000,1220000",
          "2028:Q4,TopPt1,31200000,137000",
      ]) + "\n"
      age_csv = "\n".join([
          "Date,Category,Net worth,Household count",
          "2028:Q2,ageunder40,12000000,38000000",
          "2028:Q2,age40to54,40000000,32000000",
          "2028:Q2,age55to69,75000000,34000000",
          "2028:Q2,age70plus,70000000,31000000",
          "2028:Q4,ageunder40,13200000,38000000",
          "2028:Q4,age40to54,44800000,32000000",
          "2028:Q4,age55to69,84000000,34000000",
          "2028:Q4,age70plus,78400000,31000000",
      ]) + "\n"
      zf.writestr("dfa-networth-levels-detail.csv", nw_csv)
      zf.writestr("dfa-age-levels-detail.csv", age_csv)
    dfa_zip_bytes = dfa_buf.getvalue()

    dfa_info = parse_dfa_zip(dfa_zip_bytes, "2028:Q2")
    self.assertEqual(dfa_info["latestQuarter"], "2028:Q4")
    self.assertAlmostEqual(dfa_info["tierRatios"]["Next9"], 1.15, places=3)
    proj = apply_dfa_projection(parsed_scf, dfa_info)
    # Negative 1st percentile stays un-inflated while positive 95th scales up
    self.assertEqual(proj["all"]["points"][0][1], parsed_scf["all"]["points"][0][1])
    self.assertGreater(dict(proj["all"]["points"])[95], dict(parsed_scf["all"]["points"])[95])

    def fake_fetcher(url: str) -> bytes:
      if url == FED_SCF_INDEX_URL:
        return fake_idx.encode("utf-8")
      if url.endswith("scfp2028excel.zip"):
        return scf_zip_bytes
      if url == FED_DFA_ZIP_URL:
        return dfa_zip_bytes
      raise ValueError(f"Unexpected URL {url}")

    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      html_out = build_html(tmp / "dash.html")
      srv = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_out,
          vault_path=tmp / "vault.json",
          imports_dir=tmp / "imports",
          archive_dir=tmp / "archive",
          snaptrade_config_path=tmp / "snaptrade_config.json",
          fed_cache_path=tmp / "fed_benchmarks.json",
          fed_fetcher=fake_fetcher,
      )
      port = srv.server_address[1]
      t = threading.Thread(target=srv.serve_forever, daemon=True)
      t.start()
      try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/fed/refresh",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
          res = json.loads(r.read().decode("utf-8"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["fedBenchmarks"]["source"], "live_fed")
        self.assertEqual(res["fedBenchmarks"]["scfYear"], 2028)
        self.assertEqual(res["fedBenchmarks"]["dfaQuarter"], "2028:Q4")
        self.assertTrue((tmp / "fed_benchmarks.json").is_file())

        # Reloading FedBenchmarkManager from cache retains 2028 SCF + 2028:Q4 DFA offline
        mgr2 = FedBenchmarkManager(tmp / "fed_benchmarks.json", fetcher=fake_fetcher)
        meta2 = mgr2.public_meta()
        self.assertEqual(meta2["scfYear"], 2028)
        self.assertEqual(meta2["dfaQuarter"], "2028:Q4")
      finally:
        srv.shutdown()
        srv.server_close()

  def test_fixed_assets_house_car_estimation_and_server_crud(self) -> None:
    import io
    from py.fixed_assets import (
        decode_vin_nhtsa,
        estimate_car_value,
        estimate_house_value,
        _ZHVI_CACHE,
    )

    _ZHVI_CACHE.clear()
    fake_census = json.dumps({
        "result": {
            "addressMatches": [{
                "matchedAddress": "1600 AMPHITHEATRE PKWY, MOUNTAIN VIEW, CA, 94043",
                "addressComponents": {"city": "MOUNTAIN VIEW", "state": "CA", "zip": "94043"},
                "coordinates": {"x": -122.084, "y": 37.422},
            }]
        }
    }).encode("utf-8")
    fake_nhtsa_models = json.dumps({
        "Count": 2,
        "Results": [{"Model_Name": "Model 3"}, {"Model_Name": "Model Y"}],
    }).encode("utf-8")
    fake_nhtsa_vin = json.dumps({
        "Count": 1,
        "Results": [{
            "ModelYear": "2023",
            "Make": "TESLA",
            "Model": "Model Y",
            "Trim": "Long Range",
            "BodyClass": "Sport Utility Vehicle (SUV)",
            "FuelTypePrimary": "Electric",
        }],
    }).encode("utf-8")
    fake_zhvi_csv = (
        "RegionID,SizeRank,RegionName,RegionType,StateName,State,City,Metro,CountyName,"
        "2021-06-30,2025-11-30,2026-11-30\n"
        "97564,120,94043,zip,CA,CA,Mountain View,San Jose,Santa Clara,1600000,1920000,2000000\n"
    ).encode("utf-8")

    def fake_fetcher(url: str) -> bytes:
      if "geocoding.geo.census.gov" in url:
        return fake_census
      if "DecodeVinValues" in url:
        return fake_nhtsa_vin
      if "GetModelsForMakeYear" in url:
        return fake_nhtsa_models
      raise ValueError(f"Unexpected URL {url}")

    def fake_stream(url: str):
      return io.BytesIO(fake_zhvi_csv)

    # 1. House estimate: direct ZIP ZHVI + purchase-price indexed appreciation
    h1 = estimate_house_value(
        address="1600 Amphitheatre Pkwy, Mountain View, CA 94043",
        property_type="sfr",
        bedrooms=4,
        fetcher=fake_fetcher,
        stream_opener=fake_stream,
    )
    self.assertEqual(h1["estimatedValue"], 2000000)
    self.assertEqual(h1["valuationMeta"]["zip"], "94043")
    self.assertIn("redfin.com", h1["valuationMeta"]["redfinUrl"])
    self.assertGreaterEqual(len(h1["history"]), 3)

    h2 = estimate_house_value(
        address="1600 Amphitheatre Pkwy, Mountain View, CA 94043",
        property_type="sfr",
        bedrooms=4,
        purchase_price=1500000,
        purchase_date="2021-06-15",
        fetcher=fake_fetcher,
        stream_opener=fake_stream,
    )
    # 2,000,000 / 1,600,000 = 1.25x -> 1,500,000 * 1.25 = 1,875,000
    self.assertEqual(h2["estimatedValue"], 1875000)

    # 2. Car VIN decode & valuation
    vin_dec = decode_vin_nhtsa("5YJYGDEE1PF123456", fetcher=fake_fetcher)
    self.assertEqual((vin_dec["year"], vin_dec["make"], vin_dec["model"]), (2023, "Tesla", "Model Y"))
    c1 = estimate_car_value(year=2023, make="Tesla", model="Model Y", trim_tier="mid", mileage=28000, condition="good", fetcher=fake_fetcher)
    self.assertTrue(c1["valuationMeta"]["nhtsaVerified"])
    self.assertGreater(c1["estimatedValue"], 18000)
    self.assertLess(c1["estimatedValue"], 45000)

    # 3. Server API round-trip: estimate -> save -> vault account/history sync -> refresh -> delete
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      html_out = build_html(tmp / "dash.html")
      srv = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_out,
          vault_path=tmp / "vault.json",
          imports_dir=tmp / "imports",
          archive_dir=tmp / "archive",
          snaptrade_config_path=tmp / "snaptrade_config.json",
          fed_cache_path=tmp / "fed_benchmarks.json",
          fixed_asset_fetcher=fake_fetcher,
          fixed_asset_stream_opener=fake_stream,
      )
      port = srv.server_address[1]
      t = threading.Thread(target=srv.serve_forever, daemon=True)
      t.start()
      try:
        def post_json(ep: str, body: dict) -> dict:
          req = urllib.request.Request(
              f"http://127.0.0.1:{port}{ep}",
              data=json.dumps(body).encode("utf-8"),
              method="POST",
              headers={"Content-Type": "application/json"},
          )
          with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

        est_res = post_json("/api/fixed-assets/estimate", {"kind": "house", "address": "1600 Amphitheatre Pkwy, Mountain View, CA 94043", "bedrooms": 4})
        self.assertTrue(est_res["ok"])
        self.assertEqual(est_res["estimate"]["estimatedValue"], 2000000)

        save_res = post_json("/api/fixed-assets/save", {
            "asset": {
                "kind": "house",
                "name": "Mountain View Home",
                "estimatedValue": 2000000,
                "loanBalance": 400000,
                "valuationMode": "auto",
                "valuationSource": est_res["estimate"]["valuationSource"],
                "valuationMeta": est_res["estimate"]["valuationMeta"],
                "history": est_res["estimate"]["history"],
                "includeInNetWorth": True,
            }
        })
        self.assertTrue(save_res["ok"])
        aid = save_res["asset"]["id"]
        self.assertEqual(save_res["vault"]["accounts"][aid]["currentValue"], 1600000.0)
        self.assertEqual(save_res["vault"]["accounts"][aid]["taxBucket"], "real_estate")
        self.assertTrue(any(pt["accountId"] == aid for pt in save_res["vault"]["balanceHistory"]))

        ref_res = post_json("/api/fixed-assets/refresh", {"id": aid})
        self.assertTrue(ref_res["ok"] and ref_res["updated"] == 1)

        # Toggle global switch OFF -> excluded from vault.accounts & balanceHistory while fixedAssets preserved
        off_res = post_json("/api/vault", {"settings": {"includeFixedAssetsInNetWorth": False}})
        self.assertTrue(off_res["ok"])
        self.assertEqual(len(off_res["vault"]["fixedAssets"]), 1)
        self.assertNotIn(aid, off_res["vault"]["accounts"])
        self.assertFalse(any(pt["accountId"] == aid for pt in off_res["vault"]["balanceHistory"]))

        # Toggle global switch ON -> restored into vault.accounts & balanceHistory
        on_res = post_json("/api/vault", {"settings": {"includeFixedAssetsInNetWorth": True}})
        self.assertTrue(on_res["ok"])
        self.assertIn(aid, on_res["vault"]["accounts"])
        self.assertEqual(on_res["vault"]["accounts"][aid]["currentValue"], 1600000.0)

        del_res = post_json("/api/fixed-assets/delete", {"id": aid})
        self.assertTrue(del_res["ok"] and del_res["removed"])
        self.assertNotIn(aid, del_res["vault"]["accounts"])
        self.assertFalse(any(pt["accountId"] == aid for pt in del_res["vault"]["balanceHistory"]))
      finally:
        srv.shutdown()
        srv.server_close()

  def test_after_hours_yahoo_null_bar_stale_broker_reconcile_and_429_guard(self) -> None:
    import datetime as dt
    from zoneinfo import ZoneInfo
    from py.market_quotes import (
        _parse_yahoo_chart_quote,
        enrich_positions_with_quotes,
        reconcile_stale_position_prices,
    )
    from py.snaptrade_client import SnapTradeClient, fetch_and_normalize_snaptrade

    et = ZoneInfo("America/New_York")
    # 1. Yahoo v8 after-hours payload with trailing None close bar for today (2026-12-22):
    #    must use regularMarketTime for tradeDate ('2026-12-22') and Dec 21 close (NOT Fri Dec 18!).
    ts_dec18 = int(dt.datetime(2026, 12, 18, 9, 30, tzinfo=et).timestamp())
    ts_dec21 = int(dt.datetime(2026, 12, 21, 9, 30, tzinfo=et).timestamp())
    ts_dec22 = int(dt.datetime(2026, 12, 22, 9, 30, tzinfo=et).timestamp())
    reg_dec22_close = int(dt.datetime(2026, 12, 22, 16, 0, tzinfo=et).timestamp())

    ah_etht = {
        "chart": {
            "result": [{
                "meta": {
                    "regularMarketPrice": 5.55,
                    "regularMarketTime": reg_dec22_close,
                    "chartPreviousClose": 4.78,
                },
                "timestamp": [ts_dec18, ts_dec21, ts_dec22],
                "indicators": {"quote": [{"close": [5.38, 5.16, None]}]},
            }]
        }
    }
    q_etht = _parse_yahoo_chart_quote("ETHT", ah_etht)
    self.assertIsNotNone(q_etht)
    assert q_etht is not None
    self.assertEqual(q_etht["tradeDate"], "2026-12-22")
    self.assertEqual(q_etht["prevDate"], "2026-12-21")
    self.assertAlmostEqual(q_etht["prevClose"], 5.16, places=4)
    self.assertAlmostEqual(q_etht["price"], 5.55, places=4)
    self.assertAlmostEqual(q_etht["change"], 0.39, places=4)

    ah_soxl = {
        "chart": {
            "result": [{
                "meta": {"regularMarketPrice": 38.15, "regularMarketTime": reg_dec22_close, "chartPreviousClose": 30.14},
                "timestamp": [ts_dec18, ts_dec21, ts_dec22],
                "indicators": {"quote": [{"close": [45.27, 44.24, None]}]},
            }]
        }
    }
    q_soxl = _parse_yahoo_chart_quote("SOXL", ah_soxl)
    assert q_soxl is not None
    self.assertEqual(q_soxl["tradeDate"], "2026-12-22")
    self.assertAlmostEqual(q_soxl["prevClose"], 44.24, places=4)

    # 2. Stale brokerage pricing reconciliation (Fidelity lagging at Dec 21 close while Schwab is at Dec 22 close):
    today_s = "2026-12-22"
    yest_s = "2026-12-21"
    accounts = {
        "FID1": {
            "id": "FID1", "snapTradeId": "st-fid-1", "name": "FID IRA", "institution": "Fidelity",
            "currentValue": 51600.0, "cashValue": 0.0, "investedValue": 51600.0, "costBasis": 52000.0,
            "totalGain": -400.0, "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": today_s,
        },
        "SCH1": {
            "id": "SCH1", "snapTradeId": "st-sch-1", "name": "SCHWAB 401K", "institution": "Charles Schwab",
            "currentValue": 93650.0, "cashValue": 0.0, "investedValue": 93650.0, "costBasis": 90000.0,
            "totalGain": 3650.0, "dayGain": 3900.0, "dayGainSource": "balance_history", "asOf": today_s,
        },
        "OLD1": {
            "id": "OLD1", "snapTradeId": "st-old-1", "name": "UNSYNCED YESTERDAY", "institution": "Fidelity",
            "currentValue": 5160.0, "cashValue": 0.0, "investedValue": 5160.0, "costBasis": 5000.0,
            "totalGain": 160.0, "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": yest_s,
        },
    }
    positions = [
        {"accountId": "FID1", "accountName": "FID IRA", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.16, "currentValue": 51600.0, "costBasis": 52000.0, "totalGain": -400.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": today_s},
        {"accountId": "SCH1", "accountName": "SCHWAB 401K", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.55, "currentValue": 55500.0, "costBasis": 51850.0, "totalGain": 3650.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": today_s},
        {"accountId": "SCH1", "accountName": "SCHWAB 401K", "symbol": "SOXL", "quantity": 1000.0, "lastPrice": 38.15, "currentValue": 38150.0, "costBasis": 38150.0, "totalGain": 0.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": today_s},
        {"accountId": "OLD1", "accountName": "UNSYNCED YESTERDAY", "symbol": "ETHT", "quantity": 1000.0, "lastPrice": 5.16, "currentValue": 5160.0, "costBasis": 5000.0, "totalGain": 160.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": yest_s},
    ]
    bh = [
        {"date": yest_s, "accountId": "FID1", "balance": 51600.0, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": today_s, "accountId": "FID1", "balance": 51600.0, "cash": 0.0, "invested": 51600.0, "source": "snaptrade_api"},
        {"date": yest_s, "accountId": "SCH1", "balance": 89750.0, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": today_s, "accountId": "SCH1", "balance": 93650.0, "cash": 0.0, "invested": 93650.0, "source": "snaptrade_api"},
        {"date": yest_s, "accountId": "OLD1", "balance": 5160.0, "cash": 0.0, "invested": 5160.0, "source": "snaptrade_api"},
    ]
    orders = [{
        "accountId": "SCH1", "symbol": "SOXL", "action": "BUY", "status": "EXECUTED",
        "filledQuantity": 1000.0, "executionPrice": 38.15, "timePlaced": "2026-12-22T00:00:00Z",
    }]
    enrich_positions_with_quotes(positions, orders=orders, fetcher=lambda syms: {"ETHT": q_etht, "SOXL": q_soxl}, force=True)
    # Today's SOXL buy in SCH1 gets exact $0.00 dayGain (not -$6,090 or -$7,120!)
    self.assertAlmostEqual(positions[2]["dayGain"], 0.0, places=2)
    self.assertEqual(positions[2]["todayBuyQty"], 1000.0)

    rec1 = reconcile_stale_position_prices(accounts, positions, bh)
    self.assertEqual(rec1, {"positionsAdjusted": 1, "accountsAdjusted": 1})
    # FID1 marked from 5.16 -> 5.55 (+$3,900) across position, account, balanceHistory & dayGain!
    self.assertAlmostEqual(positions[0]["lastPrice"], 5.55, places=4)
    self.assertAlmostEqual(positions[0]["brokerPrice"], 5.16, places=4)
    self.assertAlmostEqual(positions[0]["currentValue"], 55500.0, places=2)
    self.assertAlmostEqual(accounts["FID1"]["currentValue"], 55500.0, places=2)
    self.assertAlmostEqual(accounts["FID1"]["dayGain"], 3900.0, places=2)
    self.assertEqual(accounts["FID1"]["valuationSource"], "market_quote")
    fid_today_bh = next(pt for pt in bh if pt["accountId"] == "FID1" and pt["date"] == today_s)
    self.assertAlmostEqual(fid_today_bh["balance"], 55500.0, places=2)
    # SCH1 (already current) & OLD1 (synced yesterday, pos.asOf < quoteTradeDate) must be untouched!
    self.assertAlmostEqual(accounts["SCH1"]["currentValue"], 93650.0, places=2)
    self.assertAlmostEqual(accounts["OLD1"]["currentValue"], 5160.0, places=2)
    self.assertAlmostEqual(positions[3]["lastPrice"], 5.16, places=4)
    # Idempotency check
    rec2 = reconcile_stale_position_prices(accounts, positions, bh)
    self.assertEqual(rec2, {"positionsAdjusted": 0, "accountsAdjusted": 0})

    # 3. SnapTrade HTTP 429 throttle retry ("Expected available in 12 seconds.") + permanent-failure BH guard
    tx_state = {"calls": 0, "fail_until": 2}

    class ThrottleSnapTrade(BaseHTTPRequestHandler):
      def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

      def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/authorizations"):
          payload = [{"id": "c1", "brokerage": {"name": "Fidelity"}}]
        elif self.path.startswith("/accounts/all"):
          payload = {"results": [{"kind": "investment", "id": "a1", "connection_id": "c1", "display_name": "CD IRA", "institution_account_id": "Z88888888", "status": "open", "net_value": {"amount": "100000.00"}}]}
        elif self.path.startswith("/accounts/a1/balances/v2"):
          payload = {"net_value": {"amount": "100000.00"}, "cash": [{"currency": "USD", "amount": "100000.00"}]}
        elif self.path.startswith("/accounts/a1/positions/all"):
          payload = {"results": []}
        elif self.path.startswith("/accounts/a1/balanceHistory"):
          payload = {"history": [
              {"date": "2026-08-20", "total_value": "99100000.00"},  # 100x par-inflated raw CD history!
              {"date": "2026-08-19", "total_value": "100000.00"},
          ]}
        elif self.path.startswith("/accounts/a1/transactions"):
          tx_state["calls"] += 1
          if tx_state["calls"] <= tx_state["fail_until"]:
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            raw = b'{"detail":"Request was throttled. Expected available in 12 seconds."}'
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
          payload = {
              "data": [
                  {"transaction_id": "cd1", "type": "BUY", "date": "2026-08-20T04:00:00Z", "units": "100000", "price": "100", "amount": "-100000.00", "fee": "0", "description": "CD", "instrument": {"kind": "bond", "symbol": "46661TEST"}},
                  {"transaction_id": "cd2", "type": "SELL", "date": "2026-08-21T04:00:00Z", "units": "-100000", "price": "99", "amount": "99000.00", "fee": "0", "description": "CD", "instrument": {"kind": "bond", "symbol": "46661TEST"}},
              ],
              "pagination": {"offset": 0, "limit": 1000, "total": 2},
          }
        else:
          payload = {"results": []}
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    msrv = ThreadingHTTPServer(("127.0.0.1", 0), ThrottleSnapTrade)
    mport = msrv.server_address[1]
    threading.Thread(target=msrv.serve_forever, daemon=True).start()
    try:
      cli = SnapTradeClient("CID", "CKEY", base_url=f"http://127.0.0.1:{mport}", timeout=2.0, max_retries=2, retry_backoff_sec=0.02)
      # (a) Recovers on 3rd attempt after two HTTP 429 throttles!
      p_ok = fetch_and_normalize_snaptrade(cli, enrich_quotes=False)
      self.assertEqual(tx_state["calls"], 3)
      self.assertEqual(len(p_ok["warnings"]), 0)
      bh_aug20 = next(pt for pt in p_ok["balanceHistory"] if pt["date"] == "2026-08-20")
      self.assertTrue(bh_aug20.get("parAdjusted"))

      # (b) Even if HTTP 429 persists past all retries, raw unsanitized $99.1M point is NOT emitted
      #     and cannot clobber clean vault history!
      tx_state["calls"] = 0
      tx_state["fail_until"] = 99
      p_fail = fetch_and_normalize_snaptrade(cli, enrich_quotes=False)
      self.assertTrue(any("throttled" in w.lower() for w in p_fail["warnings"]))
      self.assertFalse(any(pt["date"] == "2026-08-20" for pt in p_fail["balanceHistory"]))

      # (c) merge_parsed_into_vault also refuses to overwrite parAdjusted point with raw 100x spike
      #     AND updates same-day positionSnapshots on re-sync!
      v = empty_vault()
      v["balanceHistory"] = [
          {"date": "2026-08-20", "accountId": "Z88888888", "balance": 100000.0, "source": "snaptrade_api", "parAdjusted": True},
      ]
      bad_parsed = {
          "kind": "snaptrade_api",
          "filename": "SnapTrade Sync (2026-12-22)",
          "sha256": "abc1",
          "sizeBytes": 0,
          "asOf": today_s,
          "accounts": {"Z88888888": {"id": "Z88888888", "name": "CD IRA", "currentValue": 105000.0, "asOf": today_s}},
          "positions": [],
          "transactions": [],
          "balanceHistory": [
              {"date": "2026-08-20", "accountId": "Z88888888", "balance": 99100000.0, "source": "snaptrade_api"},
              {"date": today_s, "accountId": "Z88888888", "balance": 105000.0, "cash": 105000.0, "source": "snaptrade_api"},
          ],
      }
      merge_parsed_into_vault(v, bad_parsed)
      aug20_v = next(pt for pt in v["balanceHistory"] if pt["date"] == "2026-08-20")
      self.assertAlmostEqual(aug20_v["balance"], 100000.0, places=2)
      self.assertAlmostEqual(v["positionSnapshots"][-1]["totalValue"], 105000.0, places=2)
      # Second same-day sync updates positionSnapshots instead of keeping stale earlier value
      bad_parsed2 = dict(bad_parsed, sha256="abc2", accounts={"Z88888888": {"id": "Z88888888", "name": "CD IRA", "currentValue": 108500.0, "asOf": today_s}})
      merge_parsed_into_vault(v, bad_parsed2)
      self.assertAlmostEqual(v["positionSnapshots"][-1]["totalValue"], 108500.0, places=2)
    finally:
      msrv.shutdown()
      msrv.server_close()

  def test_clear_single_account_data_and_resync_isolation(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      html_path = build_html(tmp / "dash.html")
      vpath = tmp / "vault.json"
      v = empty_vault()
      v["accounts"] = {
          "ACC_A": {
              "id": "ACC_A", "snapTradeId": "st-a", "name": "JING IRA", "maskedNumber": "•••1111",
              "type": "Traditional IRA", "taxBucket": "tax_deferred", "institution": "Fidelity",
              "currentValue": 100000.0, "cashValue": 5000.0, "investedValue": 95000.0,
              "costBasis": 80000.0, "dayGain": 1200.0, "totalGain": 20000.0, "asOf": "2026-12-22",
          },
          "ACC_B": {
              "id": "ACC_B", "snapTradeId": "st-b", "name": "SCHWAB 401K", "maskedNumber": "•••2222",
              "type": "401(k)", "taxBucket": "tax_deferred", "institution": "Charles Schwab",
              "currentValue": 50000.0, "cashValue": 1000.0, "investedValue": 49000.0,
              "costBasis": 40000.0, "dayGain": 500.0, "totalGain": 10000.0, "asOf": "2026-12-22",
          },
      }
      v["positions"] = [
          {"accountId": "ACC_A", "symbol": "VOO", "quantity": 190.0, "lastPrice": 500.0, "currentValue": 95000.0, "asOf": "2026-12-22"},
          {"accountId": "ACC_B", "symbol": "QQQ", "quantity": 100.0, "lastPrice": 490.0, "currentValue": 49000.0, "asOf": "2026-12-22"},
      ]
      v["transactions"] = [
          {"id": "tx_a1", "date": "2026-12-01", "accountId": "ACC_A", "category": "trade_buy", "symbol": "VOO", "amount": -95000.0},
          {"id": "tx_b1", "date": "2026-12-01", "accountId": "ACC_B", "category": "trade_buy", "symbol": "QQQ", "amount": -49000.0},
      ]
      v["orders"] = [
          {"id": "ord_a1", "accountId": "ACC_A", "symbol": "VOO", "action": "BUY", "status": "EXECUTED"},
          {"id": "ord_b1", "accountId": "ACC_B", "symbol": "QQQ", "action": "BUY", "status": "EXECUTED"},
      ]
      v["balanceHistory"] = [
          {"date": "2026-12-21", "accountId": "ACC_A", "balance": 98800.0, "source": "snaptrade_api"},
          {"date": "2026-12-22", "accountId": "ACC_A", "balance": 100000.0, "cash": 5000.0, "source": "snaptrade_api"},
          {"date": "2026-12-21", "accountId": "ACC_B", "balance": 49500.0, "source": "snaptrade_api"},
          {"date": "2026-12-22", "accountId": "ACC_B", "balance": 50000.0, "cash": 1000.0, "source": "snaptrade_api"},
      ]
      v["positionSnapshots"] = [
          {"key": "2026-12-22|ACC_A,ACC_B", "date": "2026-12-22", "accounts": {"ACC_A": 100000.0, "ACC_B": 50000.0}, "totalValue": 150000.0},
      ]
      v["statements"] = [
          {"id": "stmt_a_only", "periodEnd": "2026-11-30", "beginningValue": 90000.0, "endingValue": 95000.0, "accounts": [{"accountId": "ACC_A", "beginningValue": 90000.0, "endingValue": 95000.0}]},
          {"id": "stmt_multi", "periodEnd": "2026-11-30", "beginningValue": 135000.0, "endingValue": 145000.0, "accounts": [{"accountId": "ACC_A", "beginningValue": 90000.0, "endingValue": 95000.0}, {"accountId": "ACC_B", "beginningValue": 45000.0, "endingValue": 50000.0}]},
      ]
      vpath.write_text(json.dumps(v), encoding="utf-8")

      srv = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_path,
          vault_path=vpath,
          imports_dir=tmp / "imp",
          archive_dir=tmp / "arch",
          snaptrade_config_path=tmp / "st.json",
      )
      port = srv.server_address[1]
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base = f"http://127.0.0.1:{port}"
      try:
        # 1. Clear ACC_A via POST /api/account/clear -> ACC_A wiped to blank shell, ACC_B 100% untouched!
        req = urllib.request.Request(
            f"{base}/api/account/clear",
            data=json.dumps({"accountId": "ACC_A"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
          res = json.loads(r.read().decode("utf-8"))
        self.assertTrue(res["ok"])
        clr = res["cleared"]
        self.assertEqual(clr["accountId"], "ACC_A")
        self.assertEqual(clr["removedPositions"], 1)
        self.assertEqual(clr["removedTransactions"], 1)
        self.assertEqual(clr["removedOrders"], 1)
        self.assertEqual(clr["removedBalancePoints"], 2)
        self.assertEqual(clr["removedStatements"], 1)
        self.assertTrue(clr["keptShell"])

        nv = res["vault"]
        # Blank shell preserved for ACC_A with clearedAt & zeroed balances
        self.assertIn("ACC_A", nv["accounts"])
        self.assertEqual(nv["accounts"]["ACC_A"]["currentValue"], 0.0)
        self.assertEqual(nv["accounts"]["ACC_A"]["asOf"], "")
        self.assertTrue(nv["accounts"]["ACC_A"].get("clearedAt"))
        self.assertEqual(nv["accounts"]["ACC_A"]["snapTradeId"], "st-a")
        # ACC_B 100% unchanged!
        self.assertEqual(nv["accounts"]["ACC_B"]["currentValue"], 50000.0)
        self.assertEqual([p["accountId"] for p in nv["positions"]], ["ACC_B"])
        self.assertEqual([t["accountId"] for t in nv["transactions"]], ["ACC_B"])
        self.assertEqual([o["accountId"] for o in nv["orders"]], ["ACC_B"])
        self.assertEqual({pt["accountId"] for pt in nv["balanceHistory"]}, {"ACC_B"})
        self.assertEqual(nv["positionSnapshots"][0]["accounts"], {"ACC_B": 50000.0})
        self.assertAlmostEqual(nv["positionSnapshots"][0]["totalValue"], 50000.0)
        self.assertEqual(len(nv["statements"]), 1)
        self.assertEqual(nv["statements"][0]["id"], "stmt_multi")
        self.assertEqual([sa["accountId"] for sa in nv["statements"][0]["accounts"]], ["ACC_B"])

        # 2. Fresh sync for ACC_A cleanly repopulates ACC_A & clears clearedAt without touching ACC_B!
        fresh_sync = {
            "kind": "snaptrade_api",
            "filename": "SnapTrade Sync (2026-12-22)",
            "sha256": "fresh1",
            "sizeBytes": 0,
            "asOf": "2026-12-22",
            "accounts": {
                "ACC_A": {
                    "id": "ACC_A", "snapTradeId": "st-a", "name": "JING IRA", "institution": "Fidelity",
                    "currentValue": 112000.0, "cashValue": 2000.0, "investedValue": 110000.0,
                    "costBasis": 80000.0, "dayGain": 3000.0, "totalGain": 32000.0, "asOf": "2026-12-22",
                }
            },
            "positions": [
                {"accountId": "ACC_A", "symbol": "VOO", "quantity": 200.0, "lastPrice": 550.0, "currentValue": 110000.0, "asOf": "2026-12-22"},
            ],
            "transactions": [
                {"id": "tx_a_new", "date": "2026-12-22", "accountId": "ACC_A", "category": "trade_buy", "symbol": "VOO", "amount": -110000.0},
            ],
            "orders": [
                {"id": "ord_a_new", "accountId": "ACC_A", "symbol": "VOO", "action": "BUY", "status": "EXECUTED"},
            ],
            "balanceHistory": [
                {"date": "2026-12-21", "accountId": "ACC_A", "balance": 109000.0, "source": "snaptrade_api"},
                {"date": "2026-12-22", "accountId": "ACC_A", "balance": 112000.0, "cash": 2000.0, "source": "snaptrade_api"},
            ],
        }
        srv.vault_store.ingest_parsed(fresh_sync)
        _, after_sync = srv.vault_store.snapshot()
        self.assertAlmostEqual(after_sync["accounts"]["ACC_A"]["currentValue"], 112000.0)
        self.assertNotIn("clearedAt", after_sync["accounts"]["ACC_A"])
        self.assertAlmostEqual(after_sync["accounts"]["ACC_B"]["currentValue"], 50000.0)
        self.assertEqual(sorted(t["id"] for t in after_sync["transactions"]), ["tx_a_new", "tx_b1"])

        # 3. Unknown accountId returns HTTP 400
        bad_req = urllib.request.Request(
            f"{base}/api/account/clear",
            data=json.dumps({"accountId": "NO_SUCH_ACCT"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
          urllib.request.urlopen(bad_req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
      finally:
        srv.shutdown()
        srv.server_close()

  def test_cd_open_utc_ramp_maturity_citi_interest_xfr_and_unsettled_split_repair(self) -> None:
    import datetime as dt
    from py.snaptrade_client import (
        _map_snaptrade_activity_type,
        _sanitize_account_balance_history,
        fetch_and_normalize_snaptrade,
    )

    today = dt.date.today()
    tomorrow = today + dt.timedelta(days=1)
    buy_dt = today - dt.timedelta(days=120)
    mid_dt = today - dt.timedelta(days=60)
    two_days_ago = today - dt.timedelta(days=2)
    span_utc = (tomorrow - buy_dt).days  # 121 days (SnapTrade UTC+1 ramp after 4 PM PST!)

    def _raw_open_cd_val(d: dt.date, principal: float, true_other: float, end_px: float = 0.97) -> float:
      frac = (d - buy_dt).days / span_utc
      raw_px = 100.0 + (end_px - 100.0) * frac
      return round(true_other + principal * raw_px, 2)

    # 1a. Live SnapTrade sync after 4 PM PST (UTC+1) with open $950k par-quoted CD:
    #     unclamped raw_bh_max_date = tomorrow must de-inflate EVERY date cleanly (zero +$750k error!)
    class OpenCdUtcClient:
      def list_authorizations(self, uid, usec):
        return [{"id": "c1", "brokerage": {"name": "Fidelity"}}]
      def list_accounts(self, uid, usec):
        return [{
            "id": "a1", "connection_id": "c1", "kind": "investment",
            "display_name": "JING IRA", "institution_account_id": "Z11112222",
            "net_value": {"amount": "1021500.00"},
            "sync_status": {"balances": f"{today.isoformat()}T20:00:00"},
        }]
      def get_account_balances(self, aid, uid, usec):
        return {"net_value": {"amount": "1021500.00"}, "cash": [{"currency": "USD", "amount": "100000.00"}]}
      def get_account_positions(self, aid, uid, usec):
        return [{
            "instrument": {"kind": "bond", "symbol": "46661FJ34", "description": "JPMORGAN CD 4.7%"},
            "units": "950000", "price": "0.97", "cost_basis": "1.00", "cash_equivalent": False,
        }]
      def get_account_balance_history(self, aid, uid, usec):
        return [
            {"date": tomorrow.isoformat(), "total_value": "1021500.00"},
            {"date": today.isoformat(), "total_value": f"{_raw_open_cd_val(today, 950000.0, 100000.0):.2f}"},
            {"date": two_days_ago.isoformat(), "total_value": f"{_raw_open_cd_val(two_days_ago, 950000.0, 100000.0):.2f}"},
            {"date": mid_dt.isoformat(), "total_value": f"{_raw_open_cd_val(mid_dt, 950000.0, 100000.0):.2f}"},
            {"date": buy_dt.isoformat(), "total_value": f"{_raw_open_cd_val(buy_dt, 950000.0, 100000.0):.2f}"},
        ]
      def get_account_orders(self, aid, uid, usec):
        return []
      def get_account_transactions(self, aid, uid, usec):
        return [{
            "transaction_id": "cd_buy_1", "type": "BUY", "date": f"{buy_dt.isoformat()}T04:00:00Z",
            "units": "950000", "price": "100.00", "amount": "-950000.00", "fee": "0",
            "description": "YOU BOUGHT JPMORGAN CHASE CD",
            "instrument": {"kind": "bond", "symbol": "46661FJ34"},
        }]

    parsed_live = fetch_and_normalize_snaptrade(OpenCdUtcClient(), enrich_quotes=False)
    live_bh = {pt["date"]: pt for pt in parsed_live["balanceHistory"]}
    self.assertNotIn(tomorrow.isoformat(), live_bh)
    # True interpolated value on buy_dt = 100k + 950k*1.00 = 1,050,000; on mid_dt = ~1,035,868; on two_days_ago = ~1,022,207
    self.assertAlmostEqual(live_bh[buy_dt.isoformat()]["balance"], 1050000.0, delta=5.0)
    self.assertAlmostEqual(live_bh[two_days_ago.isoformat()]["balance"], 100000.0 + 950000.0 * (1.0 - 0.03 * ((two_days_ago - buy_dt).days / span_utc)), delta=5.0)
    self.assertTrue(live_bh[two_days_ago.isoformat()].get("parAdjusted"))

    # 1b. Offline repair self-calibrates UTC+1 ramp endpoint even after tomorrow was pruned (including small $20k CD!)
    v_off = empty_vault()
    v_off["accounts"]["SM_CD"] = {"id": "SM_CD", "name": "Small CD", "currentValue": 29400.0, "asOf": today.isoformat()}
    v_off["positions"] = [{"accountId": "SM_CD", "symbol": "46661SM01", "quantity": 20000.0, "lastPrice": 0.97, "currentValue": 19400.0}]
    v_off["transactions"] = [{
        "id": "sm_buy", "date": buy_dt.isoformat(), "accountId": "SM_CD", "category": "trade_buy",
        "symbol": "46661SM01", "quantity": 20000.0, "price": 1.0, "amount": -20000.0, "parQuoted": True,
    }]
    v_off["balanceHistory"] = [
        {"date": buy_dt.isoformat(), "accountId": "SM_CD", "balance": _raw_open_cd_val(buy_dt, 20000.0, 10000.0), "source": "snaptrade_api"},
        {"date": two_days_ago.isoformat(), "accountId": "SM_CD", "balance": _raw_open_cd_val(two_days_ago, 20000.0, 10000.0), "source": "snaptrade_api"},
        {"date": today.isoformat(), "accountId": "SM_CD", "balance": 29400.0, "cash": 10000.0, "source": "snaptrade_api"},
    ]
    rep_sm = repair_snaptrade_vault_anomalies(v_off)
    self.assertEqual(rep_sm["balancePointsFixed"], 2)
    sm_by_d = {pt["date"]: pt["balance"] for pt in v_off["balanceHistory"]}
    self.assertAlmostEqual(sm_by_d[buy_dt.isoformat()], 30000.0, delta=2.0)
    self.assertAlmostEqual(sm_by_d[two_days_ago.isoformat()], 10000.0 + 20000.0 * (1.0 - 0.03 * ((two_days_ago - buy_dt).days / span_utc)), delta=2.0)
    self.assertEqual(repair_snaptrade_vault_anomalies(v_off)["balancePointsFixed"], 0)

    # 2. CD MATURITY & REDEMPTION map to trade_sell and close par-quoted CD quantity on maturity date
    self.assertEqual(_map_snaptrade_activity_type("MATURITY", "46661FJ34", 200000.0, "CD MATURITY"), ("trade_sell", False))
    self.assertEqual(_map_snaptrade_activity_type("REDEMPTION", "46661FJ34", 200000.0, "CD REDEMPTION"), ("trade_sell", False))
    mat_txs = [
        {"date": "2026-08-01", "category": "trade_buy", "symbol": "46661MAT1", "quantity": 100000.0, "price": 1.0, "amount": -100000.0, "parQuoted": True},
        {"date": "2026-08-31", "category": "other", "symbol": "46661MAT1", "quantity": -100000.0, "price": 1.0, "amount": 100000.0, "parQuoted": True},
    ]
    mat_bh = [
        {"date": "2026-08-01", "accountId": "M1", "balance": 10010000.0, "source": "snaptrade_api"},
        {"date": "2026-08-15", "accountId": "M1", "balance": 10010000.0, "source": "snaptrade_api"},
        {"date": "2026-08-31", "accountId": "M1", "balance": 110000.0, "source": "snaptrade_api"},
        {"date": "2026-09-05", "accountId": "M1", "balance": 110500.0, "source": "snaptrade_api"},
    ]
    n_mat = _sanitize_account_balance_history(mat_bh, mat_txs, [])
    self.assertEqual(n_mat, 2)
    mat_by_d = {pt["date"]: pt for pt in mat_bh}
    self.assertAlmostEqual(mat_by_d["2026-08-01"]["balance"], 110000.0, places=2)
    self.assertAlmostEqual(mat_by_d["2026-08-15"]["balance"], 110000.0, places=2)
    self.assertAlmostEqual(mat_by_d["2026-09-05"]["balance"], 110500.0, places=2)
    self.assertFalse(mat_by_d["2026-09-05"].get("parAdjusted"))

    # 3. Citi Bank CD positive-signed INTEREST XFR TO OTHER ACCOUNT pairs
    v_citi = empty_vault()
    v_citi["accounts"]["CITI_CD1"] = {
        "id": "CITI_CD1", "name": "XXXXXXX8522", "institution": "Citi",
        "type": "Cash & Banking", "taxBucket": "cash", "currentValue": 250000.0, "asOf": "2026-04-10",
    }
    v_citi["transactions"] = [
        {"id": "c1", "date": "2026-03-02", "accountId": "CITI_CD1", "category": "interest", "amount": 900.0, "description": "INTEREST PAYMENT", "accountTypeFlag": "SnapTrade"},
        {"id": "c2", "date": "2026-03-02", "accountId": "CITI_CD1", "category": "other", "amount": 900.0, "description": "INTEREST XFR TO OTHER ACCOUNT", "accountTypeFlag": "SnapTrade"},
        {"id": "c3", "date": "2026-04-02", "accountId": "CITI_CD1", "category": "interest", "amount": 950.0, "description": "INTEREST PAYMENT", "accountTypeFlag": "SnapTrade"},
        {"id": "c4", "date": "2026-04-02", "accountId": "CITI_CD1", "category": "other", "amount": 950.0, "description": "INTEREST XFR TO OTHER ACCOUNT", "accountTypeFlag": "SnapTrade"},
    ]
    v_citi["balanceHistory"] = [
        {"date": "2026-02-01", "accountId": "CITI_CD1", "balance": 0.0, "source": "snaptrade_api"},
        {"date": "2026-02-02", "accountId": "CITI_CD1", "balance": 246300.0, "source": "snaptrade_api"},  # missing +1800 +1900 = +3700
        {"date": "2026-03-02", "accountId": "CITI_CD1", "balance": 248100.0, "source": "snaptrade_api"},  # missing +1900
        {"date": "2026-04-02", "accountId": "CITI_CD1", "balance": 250000.0, "source": "snaptrade_api"},
        {"date": "2026-04-10", "accountId": "CITI_CD1", "balance": 250000.0, "cash": 250000.0, "source": "snaptrade_api"},
    ]
    rep_citi = repair_snaptrade_vault_anomalies(v_citi)
    self.assertEqual(rep_citi["balancePointsFixed"], 2)
    self.assertEqual(rep_citi["bankingFixed"], 2)
    citi_bh = {pt["date"]: pt["balance"] for pt in v_citi["balanceHistory"]}
    self.assertAlmostEqual(citi_bh["2026-02-01"], 0.0, places=2)       # pre-opening stays $0!
    self.assertAlmostEqual(citi_bh["2026-02-02"], 250000.0, places=2)  # exact principal restored!
    self.assertAlmostEqual(citi_bh["2026-03-02"], 250000.0, places=2)  # exact principal restored!
    self.assertAlmostEqual(citi_bh["2026-04-02"], 250000.0, places=2)
    citi_tx = {t["id"]: t for t in v_citi["transactions"]}
    self.assertEqual(citi_tx["c2"]["category"], "transfer_out")
    self.assertAlmostEqual(citi_tx["c2"]["amount"], -900.0, places=2)
    self.assertTrue(citi_tx["c2"].get("signCorrected"))
    self.assertEqual(citi_tx["c4"]["amount"], -950.0)
    # 100% idempotent on 2nd pass!
    self.assertEqual(repair_snaptrade_vault_anomalies(v_citi), {
        "balancePointsFixed": 0, "parTxPricesFixed": 0, "fdicSweepsFixed": 0,
        "institutionsFixed": 0, "bankingFixed": 0, "dayGainsFixed": 0,
    })

    # 4. Reverse-split repair undoes unsettled intraday orders (+ same-day interest!) & upgrades v1 -> v2
    v_sp = empty_vault()
    v_sp["accounts"]["SP_401K"] = {
        "id": "SP_401K", "name": "401K", "institution": "Charles Schwab",
        "currentValue": 250000.0, "cashValue": 0.0, "investedValue": 250000.0, "asOf": "2026-12-22",
    }
    # Settled state on Dec 21 was $200k cash + 1,000 XYZ ($50k); on Dec 22 an unsettled order bought 5,000 SOXL @ $40 ($200k)!
    v_sp["positions"] = [
        {"accountId": "SP_401K", "symbol": "XYZ", "quantity": 1000.0, "lastPrice": 50.0, "currentValue": 50000.0},
        {"accountId": "SP_401K", "symbol": "SOXL", "quantity": 5000.0, "lastPrice": 40.0, "currentValue": 200000.0},
    ]
    v_sp["orders"] = [{
        "id": "ord_unsettled_soxl", "accountId": "SP_401K", "symbol": "SOXL", "action": "BUY",
        "status": "EXECUTED", "filledQuantity": 5000.0, "executionPrice": 40.0, "timeUpdated": "2026-12-22T15:00:00Z",
    }]
    v_sp["transactions"] = [
        {"id": "sp1", "date": "2026-01-01", "accountId": "SP_401K", "category": "trade_buy", "symbol": "XYZ", "quantity": 10000.0, "price": 5.0, "amount": -50000.0},
        {"id": "sp2", "date": "2026-06-29", "accountId": "SP_401K", "category": "corporate_action", "symbol": "XYZ", "quantity": 1000.0, "price": 0.0, "amount": 0.0, "description": "XYZ REVERSE SPLIT"},
        {"id": "sp3", "date": "2026-06-29", "accountId": "SP_401K", "category": "corporate_action", "symbol": "53656TEST", "quantity": -10000.0, "price": 0.0, "amount": 0.0, "description": "XYZ REVERSE SPLIT OLD CUSIP"},
        {"id": "sp4", "date": "2026-12-21", "accountId": "SP_401K", "category": "trade_buy", "symbol": "SOXL", "quantity": 100.0, "price": 100.0, "amount": -10000.0},
        {"id": "sp5", "date": "2026-12-21", "accountId": "SP_401K", "category": "trade_sell", "symbol": "SOXL", "quantity": -100.0, "price": 100.0, "amount": 10000.0},
        # Non-trade interest on Dec 22 must NOT suppress undoing the unsettled Dec 22 SOXL order!
        {"id": "sp6", "date": "2026-12-22", "accountId": "SP_401K", "category": "interest", "symbol": "", "quantity": 0.0, "price": 0.0, "amount": 0.05},
    ]
    v_sp["balanceHistory"] = [
        # Legacy v1 splitAdjusted=True point that was inflated by phantom 5,000 SOXL @ $100 = +$500k!
        {"date": "2026-06-28", "accountId": "SP_401K", "balance": 750000.0, "source": "snaptrade_api", "splitAdjusted": True},
        {"date": "2026-06-29", "accountId": "SP_401K", "balance": 250000.0, "source": "snaptrade_api"},
        {"date": "2026-12-22", "accountId": "SP_401K", "balance": 250000.0, "cash": 0.0, "source": "snaptrade_api"},
    ]
    rep_sp = repair_snaptrade_vault_anomalies(v_sp)
    self.assertEqual(rep_sp["balancePointsFixed"], 1)
    pt_jun28 = next(pt for pt in v_sp["balanceHistory"] if pt["date"] == "2026-06-28")
    # Reconstructed without phantom 5,000 SOXL shares: $200k settled cash + 10,000 pre-split XYZ @ $5 = $250k (minus $0.05 Dec 22 interest)
    self.assertAlmostEqual(pt_jun28["balance"], 249999.95, places=2)
    self.assertEqual(pt_jun28.get("splitRepairVersion"), 4)
    # 100% idempotent on 2nd pass!
    self.assertEqual(repair_snaptrade_vault_anomalies(v_sp)["balancePointsFixed"], 0)

  def test_plaid_hosted_link_transactions_sync_boa_linking_and_redaction(self) -> None:
    import datetime as dt

    today_s = dt.date.today().isoformat()
    d1 = (dt.date.today() - dt.timedelta(days=2)).isoformat()
    d2 = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    plaid_state = {"link_done": False, "sync_calls": 0, "removed_items": []}

    class MockPlaidServer(BaseHTTPRequestHandler):
      def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

      def do_POST(self) -> None:  # noqa: N802
        ln = int(self.headers.get("Content-Length") or "0")
        req = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
        if req.get("secret") != "plaid-prod-secret-xyz":
          raw = json.dumps({
              "error_type": "INVALID_INPUT",
              "error_code": "INVALID_API_KEYS",
              "error_message": "invalid client_id or secret provided",
          }).encode("utf-8")
          self.send_response(400)
          self.send_header("Content-Type", "application/json")
          self.send_header("Content-Length", str(len(raw)))
          self.end_headers()
          self.wfile.write(raw)
          return

        if self.path == "/institutions/get_by_id":
          payload = {"institution": {"institution_id": "ins_1", "name": "Bank of America"}}
        elif self.path == "/link/token/create":
          assert "hosted_link" in req
          payload = {
              "link_token": "link-production-abc123",
              "hosted_link_url": "https://link.plaid.com/hosted?token=link-production-abc123",
              "expiration": "2026-12-31T00:00:00Z",
          }
        elif self.path == "/link/token/get":
          if not plaid_state["link_done"]:
            payload = {"link_token": req["link_token"], "link_sessions": []}
          else:
            payload = {
                "link_token": req["link_token"],
                "link_sessions": [{
                    "link_session_id": "sess-1",
                    "finished_at": "2026-12-22T20:00:00Z",
                    "results": {
                        "item_add_results": [{
                            "public_token": "public-production-boa-999",
                            "institution": {"institution_id": "ins_1", "name": "Bank of America"},
                            "accounts": [
                                {"id": "p_chk_5753", "name": "Adv Plus Banking", "mask": "5753", "type": "depository", "subtype": "checking"},
                                {"id": "p_cc_6618", "name": "Customized Cash Rewards", "mask": "6618", "type": "credit", "subtype": "credit card"},
                            ],
                        }]
                    },
                }],
            }
        elif self.path == "/item/public_token/exchange":
          assert req["public_token"] == "public-production-boa-999"
          payload = {"access_token": "access-production-secret-token-1", "item_id": "item_boa_1"}
        elif self.path == "/accounts/balance/get":
          payload = {
              "item": {"item_id": "item_boa_1", "institution_id": "ins_1"},
              "accounts": [
                  {
                      "account_id": "p_chk_5753", "name": "Adv Plus Banking", "mask": "5753",
                      "type": "depository", "subtype": "checking",
                      "balances": {"current": 18600.00, "available": 18600.00},
                  },
                  {
                      "account_id": "p_cc_6618", "name": "Customized Cash Rewards", "mask": "6618",
                      "type": "credit", "subtype": "credit card",
                      # Plaid reports credit card balance owed as POSITIVE! Must negate to -$3,600.00!
                      "balances": {"current": 3600.00, "available": 16400.00},
                  },
              ],
          }
        elif self.path == "/transactions/sync":
          plaid_state["sync_calls"] += 1
          cur = req.get("cursor") or ""
          if not cur:
            # Page 1 of initial sync
            payload = {
                "added": [
                    {
                        "transaction_id": "ptx_pay_1", "account_id": "p_chk_5753", "date": d1,
                        "amount": -4500.00, "pending": False,  # Plaid negative = inflow (+$4,500 paycheck)
                        "merchant_name": "GOOGLE PAYROLL", "name": "GOOGLE LLC DIRECT DEP",
                        "personal_finance_category": {"primary": "INCOME", "detailed": "INCOME_WAGES"},
                    },
                    {
                        "transaction_id": "ptx_pend_skip", "account_id": "p_cc_6618", "date": today_s,
                        "amount": 19.99, "pending": True,  # Pending auth must be skipped
                        "name": "PENDING AUTH",
                    },
                ],
                "modified": [],
                "removed": [],
                "next_cursor": "cur_page_1",
                "has_more": True,
            }
          elif cur == "cur_page_1":
            # Page 2 of initial sync
            payload = {
                "added": [
                    {
                        "transaction_id": "ptx_groc_1", "account_id": "p_cc_6618", "date": d2,
                        "amount": 125.50, "pending": False,  # Plaid positive = spending (-$125.50)
                        "merchant_name": "Whole Foods Market", "name": "WHOLE FOODS MARKET #102",
                        "personal_finance_category": {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_GROCERIES"},
                    },
                    {
                        "transaction_id": "ptx_ccpay_1", "account_id": "p_cc_6618", "date": d2,
                        "amount": -500.00, "pending": False,  # CC payment = transfer_in (+$500)
                        "name": "ONLINE BANKING PAYMENT - THANK YOU",
                        "personal_finance_category": {"primary": "LOAN_PAYMENTS", "detailed": "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"},
                    },
                ],
                "modified": [],
                "removed": [],
                "next_cursor": "cur_final_1",
                "has_more": False,
            }
          else:
            # Incremental sync: modifies grocery amount & removes payroll tx
            payload = {
                "added": [],
                "modified": [{
                    "transaction_id": "ptx_groc_1", "account_id": "p_cc_6618", "date": d2,
                    "amount": 130.00, "pending": False,
                    "merchant_name": "Whole Foods Market", "name": "WHOLE FOODS MARKET #102 ADJUSTED",
                    "personal_finance_category": {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_GROCERIES"},
                }],
                "removed": [{"transaction_id": "ptx_pay_1"}],
                "next_cursor": "cur_final_2",
                "has_more": False,
            }
        elif self.path == "/item/remove":
          plaid_state["removed_items"].append(req.get("access_token"))
          payload = {"request_id": "rm_1"}
        else:
          payload = {}

        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    psrv = ThreadingHTTPServer(("127.0.0.1", 0), MockPlaidServer)
    pport = psrv.server_address[1]
    threading.Thread(target=psrv.serve_forever, daemon=True).start()

    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      html_out = build_html(tmp / "dash.html")
      vpath = tmp / "vault.json"
      # Pre-seed vault with existing SnapTrade BoA accounts (5753 & 6618) + an overlapping Empower tx!
      v0 = empty_vault()
      v0["accounts"] = {
          "ST_BOA_CHK": {
              "id": "ST_BOA_CHK", "snapTradeId": "st-boa-1", "name": "Adv Plus Banking- 5753",
              "maskedNumber": "****5753", "type": "Cash & Banking", "taxBucket": "cash",
              "institution": "Bank of America", "currentValue": 18500.0, "asOf": d1, "txSyncPending": True,
          },
          "ST_BOA_CC": {
              "id": "ST_BOA_CC", "snapTradeId": "st-boa-2", "name": "Customized Cash Rewards Visa Signature- 6618",
              "maskedNumber": "****6618", "type": "Credit Card", "taxBucket": "liability",
              "institution": "Bank of America", "currentValue": -3500.0, "asOf": d1, "txSyncPending": True,
          },
      }
      v0["transactions"] = [{
          "id": "emp_overlap_groc", "date": d2, "accountId": "ST_BOA_CC", "accountName": "Customized Cash Rewards Visa Signature- 6618",
          "action": "Whole Foods", "category": "spending", "empowerCategory": "Groceries",
          "amount": -125.50, "accountTypeFlag": "Empower", "isSweep": False,
      }]
      vpath.write_text(json.dumps(v0), encoding="utf-8")

      plaid_cfg = tmp / "plaid_config.json"
      srv = create_server(
          host="127.0.0.1",
          port=0,
          html_path=html_out,
          vault_path=vpath,
          imports_dir=tmp / "imp",
          archive_dir=tmp / "arch",
          snaptrade_config_path=tmp / "st.json",
          plaid_config_path=plaid_cfg,
          plaid_base_url=f"http://127.0.0.1:{pport}",
      )
      port = srv.server_address[1]
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base = f"http://127.0.0.1:{port}"
      try:
        def post_j(ep: str, body: dict) -> dict:
          req = urllib.request.Request(
              f"{base}{ep}",
              data=json.dumps(body).encode("utf-8"),
              headers={"Content-Type": "application/json"},
              method="POST",
          )
          with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

        # 1. Invalid secret rejected BEFORE writing plaid_config.json
        with self.assertRaises(urllib.error.HTTPError) as bad_ctx:
          post_j("/api/plaid/config", {"clientId": "plaid-cid-1", "secret": "wrong-secret", "env": "production"})
        self.assertEqual(bad_ctx.exception.code, 400)
        self.assertFalse(plaid_cfg.exists())

        # 2. Valid credentials save with 0600 & redact secret in status
        cfg_res = post_j("/api/plaid/config", {"clientId": "plaid-cid-1", "secret": "plaid-prod-secret-xyz", "env": "production", "autoSyncHours": 6})
        self.assertTrue(cfg_res["ok"] and cfg_res["plaid"]["configured"])
        self.assertNotIn("secret", cfg_res["plaid"])
        self.assertEqual(plaid_cfg.stat().st_mode & 0o777, 0o600)

        # 3. Start Hosted Link -> poll before completion -> complete OAuth -> poll exchanges public_token
        lnk_res = post_j("/api/plaid/link/start", {})
        self.assertTrue(lnk_res["ok"] and "hosted" in lnk_res["hostedLinkUrl"])
        p_wait = post_j("/api/plaid/link/poll", {"autoSync": False})
        self.assertFalse(p_wait["completed"])
        plaid_state["link_done"] = True
        p_done = post_j("/api/plaid/link/poll", {"autoSync": False})
        self.assertTrue(p_done["completed"])
        self.assertEqual(p_done["linkedItems"], ["item_boa_1"])
        # Ensure access_token is NEVER leaked in public status!
        self.assertNotIn("access-production-secret-token-1", json.dumps(p_done["plaid"]))

        # 4. Synchronous wait=1 sync: paginates 2 pages, links onto ST_BOA_CHK & ST_BOA_CC (zero dup accounts!),
        #    negates CC balance to -$3,600, supersedes Empower overlap, skips pending, reconstructs daily history!
        sync1 = post_j("/api/plaid/sync?wait=1", {"fullResync": False})
        self.assertTrue(sync1["ok"])
        v1 = sync1["vault"]
        self.assertEqual(sorted(v1["accounts"].keys()), ["ST_BOA_CC", "ST_BOA_CHK"])  # ZERO duplicate accounts!
        self.assertAlmostEqual(v1["accounts"]["ST_BOA_CHK"]["currentValue"], 18600.0, places=2)
        self.assertAlmostEqual(v1["accounts"]["ST_BOA_CC"]["currentValue"], -3600.0, places=2)
        self.assertFalse(v1["accounts"]["ST_BOA_CHK"].get("txSyncPending"))
        self.assertEqual(v1["accounts"]["ST_BOA_CHK"].get("plaidAccountId"), "p_chk_5753")
        # 3 posted Plaid txs; Empower overlap superseded (crossSourceDedup == 1); pending skipped
        self.assertEqual(len(v1["transactions"]), 3)
        self.assertEqual(sync1["summary"]["crossSourceDedup"], 1)
        by_desc = {t["description"]: t for t in v1["transactions"]}
        self.assertAlmostEqual(by_desc["GOOGLE LLC DIRECT DEP"]["amount"], 4500.0, places=2)
        self.assertEqual(by_desc["GOOGLE LLC DIRECT DEP"]["category"], "contribution")
        self.assertAlmostEqual(by_desc["WHOLE FOODS MARKET #102"]["amount"], -125.50, places=2)
        self.assertEqual(by_desc["WHOLE FOODS MARKET #102"]["empowerCategory"], "Groceries")
        self.assertAlmostEqual(by_desc["ONLINE BANKING PAYMENT - THANK YOU"]["amount"], 500.0, places=2)
        self.assertEqual(by_desc["ONLINE BANKING PAYMENT - THANK YOU"]["category"], "transfer_in")

        # Verify backwards daily balance reconstruction for BOTH checking & credit card:
        # Checking: today=18600, d1 had +4500 deposit -> d2=18600, d1=18600 (before d1 would be 14100)
        # CC: today=-3600, d2 had net (-125.50 + 500.00 = +374.50) -> end-of-d2=-3600, end-of-d1=-3974.50!
        cc_bh = {pt["date"]: pt["balance"] for pt in v1["balanceHistory"] if pt["accountId"] == "ST_BOA_CC"}
        self.assertAlmostEqual(cc_bh[today_s], -3600.0, places=2)
        self.assertAlmostEqual(cc_bh[d2], -3600.0, places=2)
        # Check checking history exists from d1 through today
        chk_bh = {pt["date"]: pt["balance"] for pt in v1["balanceHistory"] if pt["accountId"] == "ST_BOA_CHK"}
        self.assertIn(d1, chk_bh)
        self.assertAlmostEqual(chk_bh[today_s], 18600.0, places=2)

        # 5. Incremental sync applies modified tx (-$130.00) & removes deleted tx (ptx_pay_1)!
        sync2 = post_j("/api/plaid/sync?wait=1", {"fullResync": False})
        v2 = sync2["vault"]
        self.assertEqual(len(v2["transactions"]), 2)
        groc_mod = next(t for t in v2["transactions"] if "WHOLE FOODS" in t["description"])
        self.assertAlmostEqual(groc_mod["amount"], -130.0, places=2)

        # 6. Remove item & disconnect cleans up cleanly
        rm_res = post_j("/api/plaid/item/remove", {"itemId": "item_boa_1"})
        self.assertEqual(rm_res["plaid"]["linkedItemsCount"], 0)
        self.assertEqual(plaid_state["removed_items"], ["access-production-secret-token-1"])
        disc_res = post_j("/api/plaid/disconnect", {})
        self.assertFalse(disc_res["plaid"]["configured"])
        self.assertFalse(plaid_cfg.exists())
      finally:
        srv.shutdown()
        srv.server_close()
        psrv.shutdown()
        psrv.server_close()

  def test_exdiv_and_snapshot_unadjusted_prev_close_reconciliation(self) -> None:
    import datetime as dt
    from zoneinfo import ZoneInfo
    from py.market_quotes import (
        _parse_yahoo_unadjusted_prev_close,
        enrich_positions_with_quotes,
        reconcile_prev_close_with_snapshots,
        reconcile_stale_position_prices,
    )

    et = ZoneInfo("America/New_York")
    ts_dec21 = int(dt.datetime(2026, 12, 21, 9, 30, tzinfo=et).timestamp())
    ts_dec22 = int(dt.datetime(2026, 12, 22, 9, 30, tzinfo=et).timestamp())
    ts_dec23 = int(dt.datetime(2026, 12, 23, 9, 30, tzinfo=et).timestamp())

    # 1. _parse_yahoo_unadjusted_prev_close recovers exact unadjusted bar when Dec 22 is valid,
    #    and safely returns None when Dec 22 is null (refusing to fall back to Dec 21!).
    valid_5d = {
        "chart": {
            "result": [{
                "timestamp": [ts_dec21, ts_dec22, ts_dec23],
                "indicators": {"quote": [{"close": [5.16, 5.55, 5.4774]}]},
            }]
        }
    }
    self.assertEqual(_parse_yahoo_unadjusted_prev_close(valid_5d, "2026-12-23"), (5.55, "2026-12-22"))

    null_yest_5d = {
        "chart": {
            "result": [{
                "timestamp": [ts_dec21, ts_dec22, ts_dec23],
                "indicators": {"quote": [{"close": [5.16, None, 5.4774]}]},
            }]
        }
    }
    self.assertIsNone(_parse_yahoo_unadjusted_prev_close(null_yest_5d, "2026-12-23"))

    # 2. Sub-penny Yahoo ex-div previousClose (ETHT 5.5347, BITU 4.2942) reconciles to unadjusted
    #    prior-day snapshot (5.55, 4.31), while normal exact-cent Yahoo closes (YINN 19.36) are NOT
    #    overridden by an intraday yesterday snapshot (19.60)!
    snaps = {
        "2026-12-22": {"ETHT": 5.55, "BITU": 4.31, "YINN": 19.60, "DIV2": 10.00},
        "2026-12-23": {"ETHT": 5.55, "BITU": 4.31, "YINN": 19.36, "DIV2": 10.00},
    }
    positions = [
        {"accountId": "FID1", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.55, "currentValue": 55500.0, "costBasis": 52000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
        {"accountId": "FID1", "symbol": "BITU", "quantity": 10000.0, "lastPrice": 4.31, "currentValue": 43100.0, "costBasis": 40000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
        {"accountId": "FID1", "symbol": "YINN", "quantity": 1000.0, "lastPrice": 19.36, "currentValue": 19360.0, "costBasis": 18000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
        {"accountId": "FID1", "symbol": "DIV2", "quantity": 1000.0, "lastPrice": 10.00, "currentValue": 10000.0, "costBasis": 9500.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
    ]
    fake_quotes = {
        "ETHT": {"symbol": "ETHT", "price": 5.4774, "prevClose": 5.5347, "prevCloseSource": "yahoo_1d", "change": -0.0573, "changePct": -1.04, "tradeDate": "2026-12-23"},
        "BITU": {"symbol": "BITU", "price": 4.3159, "prevClose": 4.2942, "prevCloseSource": "yahoo_1d", "change": 0.0217, "changePct": 0.51, "tradeDate": "2026-12-23"},
        "YINN": {"symbol": "YINN", "price": 19.615, "prevClose": 19.36, "prevCloseSource": "yahoo_1d", "change": 0.255, "changePct": 1.32, "tradeDate": "2026-12-23"},
        # Exact-cent $0.05 ex-div (Yahoo 9.95 vs snapshot & Fidelity frozen brokerPrice 10.00)
        "DIV2": {"symbol": "DIV2", "price": 9.98, "prevClose": 9.95, "prevCloseSource": "yahoo_1d", "change": 0.03, "changePct": 0.30, "tradeDate": "2026-12-23"},
    }
    upd = enrich_positions_with_quotes(positions, price_snapshots=snaps, fetcher=lambda syms: fake_quotes, force=True)
    self.assertEqual(upd, 4)
    by_s = {p["symbol"]: p for p in positions}
    self.assertAlmostEqual(by_s["ETHT"]["prevClose"], 5.55, places=4)
    self.assertEqual(by_s["ETHT"]["prevCloseSource"], "snapshot_unadj")
    self.assertAlmostEqual(by_s["ETHT"]["dayGain"], -726.0, places=2)  # 10000 * (5.4774 - 5.55)
    self.assertAlmostEqual(by_s["BITU"]["prevClose"], 4.31, places=4)
    self.assertAlmostEqual(by_s["BITU"]["dayGain"], 59.0, places=2)  # 10000 * (4.3159 - 4.31)
    # YINN must keep Yahoo's 19.36 (NOT stale intraday snapshot 19.60!)
    self.assertAlmostEqual(by_s["YINN"]["prevClose"], 19.36, places=4)
    self.assertEqual(by_s["YINN"]["prevCloseSource"], "yahoo_1d")
    self.assertAlmostEqual(by_s["YINN"]["dayGain"], 255.0, places=2)
    # Exact-cent ex-div corroborated by Fidelity brokerPrice=10.00 -> 10.00!
    self.assertAlmostEqual(by_s["DIV2"]["prevClose"], 10.00, places=4)
    self.assertAlmostEqual(by_s["DIV2"]["dayGain"], -20.0, places=2)

    # 3. Legacy vault rescue (no prevCloseSource, stale 2-day-old prevClose=5.16) + stale Fidelity price mark-to-market
    #    also updates priceSnapshots["2026-12-23"] so tomorrow's snapshot isn't stuck at 5.55!
    accts = {
        "FID1": {
            "id": "FID1", "snapTradeId": "st-fid-1", "name": "FID IRA", "institution": "Fidelity",
            "currentValue": 55500.0, "cashValue": 0.0, "investedValue": 55500.0, "costBasis": 52000.0,
            "totalGain": 3500.0, "dayGain": 0.0, "asOf": "2026-12-23",
        }
    }
    legacy_pos = [{
        "accountId": "FID1", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.55,
        "marketQuotePrice": 5.4774, "prevClose": 5.16, "dayGain": 3174.0, "dayGainPct": 6.10,
        "dayGainSource": "market_quote", "currentValue": 55500.0, "costBasis": 52000.0,
        "totalGain": 3500.0, "isCoreCash": False, "asOf": "2026-12-23", "quoteTradeDate": "2026-12-23",
    }]
    legacy_snaps = {"2026-12-22": {"ETHT": 5.55}, "2026-12-23": {"ETHT": 5.55}}
    fixed = reconcile_prev_close_with_snapshots(legacy_pos, legacy_snaps)
    self.assertEqual(fixed, 1)
    self.assertAlmostEqual(legacy_pos[0]["prevClose"], 5.55, places=4)
    self.assertAlmostEqual(legacy_pos[0]["dayGain"], -726.0, places=2)
    rec = reconcile_stale_position_prices(accts, legacy_pos, [], price_snapshots=legacy_snaps)
    self.assertEqual(rec, {"positionsAdjusted": 1, "accountsAdjusted": 1})
    self.assertAlmostEqual(legacy_pos[0]["lastPrice"], 5.4774, places=4)
    self.assertAlmostEqual(legacy_snaps["2026-12-23"]["ETHT"], 5.4774, places=4)

  def test_cross_brokerage_networth_and_holdings_day_change_consistency(self) -> None:
    from py.market_quotes import enrich_positions_with_quotes, reconcile_stale_position_prices

    # 1. Cross-brokerage price-timestamp alignment:
    #    Fidelity lags at yesterday's close (ETHT=5.55), Schwab lags at earlier intraday sync (ETHT=5.485, SOXL=38.74),
    #    while live Yahoo quote is ETHT=5.465, SOXL=38.89. BOTH brokerages must mark to the same live quote so
    #    Total Net Worth Today's Change == sum(Holdings Today's Profit) + Cash changes!
    accounts = {
        "FID1": {
            "id": "FID1", "snapTradeId": "st-fid", "name": "FID IRA", "institution": "Fidelity",
            "currentValue": 55500.0, "cashValue": 0.0, "investedValue": 55500.0, "costBasis": 52000.0,
            "totalGain": 3500.0, "dayGain": 0.0, "asOf": "2026-12-23",
        },
        "SCH1": {
            "id": "SCH1", "snapTradeId": "st-sch", "name": "SCHWAB 401K", "institution": "Charles Schwab",
            "currentValue": 94332.66, "cashValue": 742.66, "investedValue": 93590.0, "costBasis": 90000.0,
            "totalGain": 3590.0, "dayGain": 240.93, "asOf": "2026-12-23",
        },
        # Account whose yesterday snapshot was captured intraday at 11 AM (ETHT=5.30 -> $53,000 instead of close $55,500)
        "INTRADAY_YEST": {
            "id": "INTRADAY_YEST", "snapTradeId": "st-iy", "name": "FID ROTH", "institution": "Fidelity",
            "currentValue": 55600.0, "cashValue": 100.0, "investedValue": 55500.0, "costBasis": 50000.0,
            "totalGain": 5500.0, "dayGain": 2500.0, "asOf": "2026-12-23",
        },
        # Account with a real trade today must NOT have yesterday's balanceHistory calibrated
        "TRADED_TODAY": {
            "id": "TRADED_TODAY", "snapTradeId": "st-tt", "name": "FID TRADE", "institution": "Fidelity",
            "currentValue": 55500.0, "cashValue": 0.0, "investedValue": 55500.0, "costBasis": 52000.0,
            "totalGain": 3500.0, "dayGain": 2500.0, "asOf": "2026-12-23",
        },
    }
    positions = [
        {"accountId": "FID1", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.55, "currentValue": 55500.0, "costBasis": 52000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
        {"accountId": "SCH1", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.485, "currentValue": 54850.0, "costBasis": 52000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
        {"accountId": "SCH1", "symbol": "SOXL", "quantity": 1000.0, "lastPrice": 38.74, "currentValue": 38740.0, "costBasis": 38000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
        {"accountId": "INTRADAY_YEST", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.55, "currentValue": 55500.0, "costBasis": 50000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
        {"accountId": "TRADED_TODAY", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.55, "currentValue": 55500.0, "costBasis": 52000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
    ]
    bh = [
        {"date": "2026-12-22", "accountId": "FID1", "balance": 55500.0, "cash": 0.0, "invested": 55500.0, "source": "snaptrade_api"},
        {"date": "2026-12-23", "accountId": "FID1", "balance": 55500.0, "cash": 0.0, "invested": 55500.0, "source": "snaptrade_api"},
        # Schwab 401K had $441.73 cash yesterday and $742.66 cash today (+$300.93 dividend)
        {"date": "2026-12-22", "accountId": "SCH1", "balance": 94091.73, "cash": 441.73, "invested": 93650.0, "source": "snaptrade_api"},
        {"date": "2026-12-23", "accountId": "SCH1", "balance": 94332.66, "cash": 742.66, "invested": 93590.0, "source": "snaptrade_api"},
        # INTRADAY_YEST had intraday 11 AM snapshot ($53,000 invested + $100 cash) instead of $55,500 close
        {"date": "2026-12-22", "accountId": "INTRADAY_YEST", "balance": 53100.0, "cash": 100.0, "invested": 53000.0, "source": "snaptrade_api"},
        {"date": "2026-12-23", "accountId": "INTRADAY_YEST", "balance": 55600.0, "cash": 100.0, "invested": 55500.0, "source": "snaptrade_api"},
        # TRADED_TODAY had a trade today so yesterday's $53,000 must stay untouched
        {"date": "2026-12-22", "accountId": "TRADED_TODAY", "balance": 53000.0, "cash": 0.0, "invested": 53000.0, "source": "snaptrade_api"},
        {"date": "2026-12-23", "accountId": "TRADED_TODAY", "balance": 55500.0, "cash": 0.0, "invested": 55500.0, "source": "snaptrade_api"},
    ]
    orders = [{
        "accountId": "TRADED_TODAY", "symbol": "ETHT", "action": "BUY", "status": "EXECUTED",
        "filledQuantity": 500.0, "executionPrice": 5.50, "timePlaced": "2026-12-23T14:30:00Z",
    }]
    quotes = {
        "ETHT": {"symbol": "ETHT", "price": 5.465, "prevClose": 5.55, "prevCloseSource": "yahoo_1d", "change": -0.085, "changePct": -1.53, "tradeDate": "2026-12-23"},
        "SOXL": {"symbol": "SOXL", "price": 38.89, "prevClose": 38.15, "prevCloseSource": "yahoo_1d", "change": 0.74, "changePct": 1.94, "tradeDate": "2026-12-23"},
    }
    enrich_positions_with_quotes(positions, orders=orders, fetcher=lambda syms: quotes, force=True)
    rec = reconcile_stale_position_prices(accounts, positions, bh, orders=orders)
    self.assertEqual(rec["positionsAdjusted"], 5)
    self.assertEqual(rec["accountsAdjusted"], 4)

    # Fidelity AND Schwab now share exact live price 5.465 for ETHT and 38.89 for SOXL!
    self.assertAlmostEqual(positions[0]["lastPrice"], 5.465, places=4)
    self.assertAlmostEqual(positions[1]["lastPrice"], 5.465, places=4)
    self.assertAlmostEqual(positions[2]["lastPrice"], 38.89, places=4)
    # FID1 Today's Change == Holdings Today's Profit (-$850.00)
    self.assertAlmostEqual(accounts["FID1"]["dayGain"], -850.0, places=2)
    # SCH1 Today's Change == Holdings (-$850 + $740 = -$110) + Cash dividend (+$300.93) == +$190.93!
    self.assertAlmostEqual(accounts["SCH1"]["currentValue"], 94282.66, places=2)
    self.assertAlmostEqual(accounts["SCH1"]["dayGain"], 190.93, places=2)
    # INTRADAY_YEST yesterday BH calibrated from $53,100 -> $55,600 so Today's Change == -$850.00!
    iy_prev = next(pt for pt in bh if pt["accountId"] == "INTRADAY_YEST" and pt["date"] == "2026-12-22")
    self.assertAlmostEqual(iy_prev["balance"], 55600.0, places=2)
    self.assertTrue(iy_prev.get("prevCloseCalibrated"))
    self.assertAlmostEqual(accounts["INTRADAY_YEST"]["dayGain"], -850.0, places=2)
    # TRADED_TODAY yesterday BH stays untouched ($53,000) because of today's BUY order!
    tt_prev = next(pt for pt in bh if pt["accountId"] == "TRADED_TODAY" and pt["date"] == "2026-12-22")
    self.assertAlmostEqual(tt_prev["balance"], 53000.0, places=2)
    self.assertFalse(tt_prev.get("prevCloseCalibrated"))

    # 2. Pre-market / weekend alignment: synced on Dec 24 before market open (quoteTradeDate=Dec 23, prevDate=Dec 23)
    #    must roll Holdings prevClose to Dec 23 close ($5.465) so Today's Profit == $0.00 (matching Account Today's Change)!
    pm_accts = {
        "PM1": {
            "id": "PM1", "snapTradeId": "st-pm", "name": "PM IRA", "institution": "Fidelity",
            "currentValue": 54650.0, "cashValue": 0.0, "investedValue": 54650.0, "costBasis": 52000.0,
            "totalGain": 2650.0, "dayGain": 0.0, "asOf": "2026-12-24",
        }
    }
    pm_pos = [{
        "accountId": "PM1", "symbol": "ETHT", "quantity": 10000.0, "lastPrice": 5.465,
        "currentValue": 54650.0, "costBasis": 52000.0, "dayGain": 0.0, "dayGainPct": 0.0,
        "isCoreCash": False, "asOf": "2026-12-24",
    }]
    pm_bh = [
        {"date": "2026-12-23", "accountId": "PM1", "balance": 54650.0, "cash": 0.0, "invested": 54650.0, "source": "snaptrade_api"},
        {"date": "2026-12-24", "accountId": "PM1", "balance": 54650.0, "cash": 0.0, "invested": 54650.0, "source": "snaptrade_api"},
    ]
    enrich_positions_with_quotes(pm_pos, fetcher=lambda syms: quotes, force=True)
    self.assertAlmostEqual(pm_pos[0]["dayGain"], -850.0, places=2)  # raw Yahoo still reports Dec 23's move
    reconcile_stale_position_prices(pm_accts, pm_pos, pm_bh)
    self.assertAlmostEqual(pm_pos[0]["prevClose"], 5.465, places=4)
    self.assertEqual(pm_pos[0]["prevCloseSource"], "prior_session_close")
    self.assertAlmostEqual(pm_pos[0]["dayGain"], 0.0, places=2)
    self.assertAlmostEqual(pm_accts["PM1"]["dayGain"], 0.0, places=2)

  def test_android_project_and_asset_sync(self) -> None:
    import shutil
    import xml.etree.ElementTree as ET
    from py.sync_android_assets import sync_android_assets

    root = Path(__file__).resolve().parent.parent
    android_dir = root / "android"
    self.assertTrue(android_dir.is_dir(), "Missing android/ project directory")

    required_files = [
        android_dir / "build.gradle.kts",
        android_dir / "settings.gradle.kts",
        android_dir / "gradle.properties",
        android_dir / "gradle" / "wrapper" / "gradle-wrapper.properties",
        android_dir / "app" / "build.gradle.kts",
        android_dir / "app" / "proguard-rules.pro",
        android_dir / "app" / "src" / "main" / "AndroidManifest.xml",
        android_dir / "app" / "src" / "main" / "java" / "com" / "mynetworth" / "app" / "MainActivity.kt",
        android_dir / "app" / "src" / "main" / "java" / "com" / "mynetworth" / "app" / "EmbeddedServerManager.kt",
        android_dir / "app" / "src" / "main" / "res" / "xml" / "network_security_config.xml",
        android_dir / "app" / "src" / "main" / "res" / "values" / "strings.xml",
        android_dir / "app" / "src" / "main" / "res" / "values-zh" / "strings.xml",
        android_dir / "app" / "src" / "main" / "res" / "values" / "colors.xml",
        android_dir / "app" / "src" / "main" / "res" / "values-night" / "colors.xml",
        android_dir / "app" / "src" / "main" / "res" / "values" / "themes.xml",
        android_dir / "app" / "src" / "main" / "res" / "mipmap-anydpi-v26" / "ic_launcher.xml",
        android_dir / "app" / "src" / "main" / "res" / "mipmap-anydpi-v26" / "ic_launcher_round.xml",
        android_dir / "app" / "src" / "main" / "res" / "drawable" / "ic_launcher_foreground.xml",
        android_dir / "README.md",
        root / "py" / "android_server.py",
        root / ".github" / "workflows" / "android-apk.yml",
    ]
    for p in required_files:
      self.assertTrue(p.is_file(), f"Missing Android project file: {p}")

    # Every XML manifest/resource must be strictly well-formed
    for xml_path in [android_dir / "app" / "src" / "main" / "AndroidManifest.xml"] + sorted(
        (android_dir / "app" / "src" / "main" / "res").rglob("*.xml")
    ):
      ET.parse(xml_path)

    app_gradle = (android_dir / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    for token in (
        'id("com.chaquo.python")',
        '"arm64-v8a"',
        '"x86_64"',
        'version = "3.12"',
        'install("tzdata")',
        'install("certifi")',
        'install("pypdf")',
    ):
      self.assertIn(token, app_gradle, f"app/build.gradle.kts missing expected token: {token}")
    # Python 3.12 on Chaquopy requires 64-bit ABIs only
    self.assertNotIn("armeabi-v7a", app_gradle)

    kt_src = (android_dir / "app" / "src" / "main" / "java" / "com" / "mynetworth" / "app" / "MainActivity.kt").read_text(encoding="utf-8")
    for token in (
        "package com.mynetworth.app",
        "EmbeddedServerManager.ensureStarted",
        "MyNetWorthAndroid",
        "fun saveFile(",
        "fun vibrateTick()",
        "__mnwHandleBack",
        "__mnwOnResume",
    ):
      self.assertIn(token, kt_src, f"MainActivity.kt missing expected token: {token}")
    self.assertNotIn("fetchServerVault", kt_src, "Standalone Android app must not depend on desktop LAN sync")

    mgr_src = (android_dir / "app" / "src" / "main" / "java" / "com" / "mynetworth" / "app" / "EmbeddedServerManager.kt").read_text(encoding="utf-8")
    for token in ("AndroidPlatform", "android_server", "start_embedded_server", "PackageInfoCompat.getLongVersionCode"):
      self.assertIn(token, mgr_src, f"EmbeddedServerManager.kt missing token: {token}")

    manifest_src = (android_dir / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    self.assertIn('android:allowBackup="false"', manifest_src)
    self.assertIn("@xml/network_security_config", manifest_src)
    self.assertIn('android:scheme="mynetworth"', manifest_src)

    net_sec = (android_dir / "app" / "src" / "main" / "res" / "xml" / "network_security_config.xml").read_text(encoding="utf-8")
    self.assertIn('cleartextTrafficPermitted="false"', net_sec)
    self.assertIn(">127.0.0.1<", net_sec)

    # Verify asset sync copies built networth_dashboard.html AND embedded Python backend
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      built_html = build_html(tmp / "networth_dashboard.html")
      shutil.copytree(root / "py", tmp / "py")
      dest_assets = tmp / "main" / "assets"
      stats = sync_android_assets(dest=dest_assets, root=tmp)
      copied = dest_assets / "networth_dashboard.html"
      self.assertTrue(copied.is_file())
      self.assertEqual(copied.read_bytes(), built_html.read_bytes())
      self.assertGreaterEqual(stats["python_files"], 10)
      py_dest = tmp / "main" / "python"
      self.assertTrue((py_dest / "android_server.py").is_file())
      self.assertTrue((py_dest / "py" / "server.py").is_file())
      self.assertTrue((py_dest / "py" / "snaptrade_client.py").is_file())
      self.assertTrue((py_dest / "py" / "plaid_client.py").is_file())
      self.assertFalse((py_dest / "py" / "sync_android_assets.py").exists())
      html_txt = copied.read_text(encoding="utf-8")
      for marker in ("mobile-bottom-nav", "mobile-more-sheet", "mobile-tf-strip", "__mnwHandleBack", "__mnwOnResume", "MyNetWorthAndroid"):
        self.assertIn(marker, html_txt, f"Built dashboard HTML missing mobile/Android marker: {marker}")
      self.assertNotIn("mobile-lan-card", html_txt)
      self.assertNotIn("android-lan-sync-section", html_txt)

  def test_android_embedded_server_and_pypdf_fallback(self) -> None:
    import types
    from unittest import mock
    from py import android_server
    from py.fidelity_parser import _extract_pdf_text_and_pages

    # 1. Verify standalone embedded server boots on 127.0.0.1, serves androidMode=true,
    #    handles OAuth deep-link trampoline, and writes vault.json privately on-device.
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      html_file = build_html(tmp / "networth_dashboard.html")
      data_dir = tmp / "android_data"
      android_server.stop_embedded_server()
      try:
        port = android_server.start_embedded_server(
            str(data_dir), str(html_file), start_background_jobs=False
        )
        self.assertGreater(port, 0)
        # Idempotent second call returns same port
        self.assertEqual(
            android_server.start_embedded_server(str(data_dir), str(html_file), start_background_jobs=False),
            port,
        )
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
          page_html = r.read().decode("utf-8")
        self.assertIn('"serverMode":true', page_html)
        self.assertIn('"androidMode":true', page_html)

        # OAuth return trampoline bounces cleanly back to mynetworth://open
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/?snaptrade=connected", timeout=5) as r:
          tramp_html = r.read().decode("utf-8")
        self.assertIn("mynetworth://open?snaptrade=connected", tramp_html)

        # Persists settings directly into data_dir/vault.json
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/vault",
            data=json.dumps({"settingsOnly": True, "settings": {"language": "zh"}}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
          res = json.loads(r.read().decode("utf-8"))
        self.assertTrue(res.get("ok"))
        self.assertTrue((data_dir / "vault.json").is_file())
        saved_v = json.loads((data_dir / "vault.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_v["settings"]["language"], "zh")
      finally:
        android_server.stop_embedded_server()

    # 2. Verify pure-Python pypdf fallback when pdftotext binary is absent (as on Android)
    fake_pypdf = types.ModuleType("pypdf")

    class _FakePage:
      def __init__(self, txt: str) -> None:
        self._txt = txt

      def extract_text(self, extraction_mode: str = "plain") -> str:
        return f"[{extraction_mode}] {self._txt}"

    class _FakeReader:
      def __init__(self, _stream: object) -> None:
        self.pages = [_FakePage("Page One"), _FakePage("Page Two")]

    fake_pypdf.PdfReader = _FakeReader  # type: ignore[attr-defined]
    with mock.patch("py.fidelity_parser.shutil.which", return_value=None):
      with mock.patch.dict(sys.modules, {"pypdf": fake_pypdf}):
        txt, pages = _extract_pdf_text_and_pages(b"%PDF-1.4 fake")
    self.assertEqual(pages, 2)
    self.assertIn("[layout] Page One", txt)
    self.assertIn("[layout] Page Two", txt)

  def test_extended_hours_pre_post_quotes_and_next_day_estimate(self) -> None:
    from py.market_quotes import (
        _parse_cnbc_extended_quote,
        enrich_positions_with_quotes,
        next_us_trading_day,
    )

    # 1. Next US trading day skips Christmas Day (Fri Dec 25, 2026) and weekend -> Mon Dec 28, 2026
    self.assertEqual(next_us_trading_day("2026-12-23"), "2026-12-24")
    self.assertEqual(next_us_trading_day("2026-12-24"), "2026-12-28")

    # 2. CNBC Live After-Hours (POST_MKT) quote
    cnbc_post = _parse_cnbc_extended_quote({
        "code": "0",
        "symbol": "NVDA",
        "curmktstatus": "POST_MKT",
        "last": "140.00",
        "previous_day_closing": "135.00",
        "last_time": "2026-12-23",
        "ExtendedMktQuote": {
            "type": "POST_MKT",
            "last": "142.80",
            "change": "+2.80",
            "change_pct": "+2.00%",
            "last_time": "2026-12-23T19:55:00.000-0500",
        },
    })
    self.assertIsNotNone(cnbc_post)
    assert cnbc_post is not None
    self.assertEqual(cnbc_post["extSession"], "post")
    self.assertEqual(cnbc_post["extSource"], "cnbc")
    self.assertAlmostEqual(cnbc_post["extPrice"], 142.8, places=4)
    self.assertAlmostEqual(cnbc_post["extChange"], 2.8, places=4)
    self.assertAlmostEqual(cnbc_post["extChangePct"], 2.0, places=2)
    self.assertEqual(cnbc_post["extDate"], "2026-12-23")
    self.assertEqual(cnbc_post["extNextTradeDate"], "2026-12-24")

    # 3. CNBC Live Pre-Market / Overnight (PRE_MKT) quote with comma-formatted price
    cnbc_pre = _parse_cnbc_extended_quote({
        "code": "0",
        "symbol": "BRK.B",
        "curmktstatus": "PRE_MKT",
        "last": "1,000.00",
        "previous_day_closing": "990.00",
        "last_time": "2026-12-23",
        "ExtendedMktQuote": {
            "type": "PRE_MKT",
            "last": "1,015.00",
            "change": "+15.00",
            "change_pct": "+1.50%",
            "last_time": "2026-12-24T01:13:42.512-0500",
        },
    })
    self.assertIsNotNone(cnbc_pre)
    assert cnbc_pre is not None
    self.assertEqual(cnbc_pre["extSession"], "pre")
    self.assertAlmostEqual(cnbc_pre["extPrice"], 1015.0, places=4)
    self.assertAlmostEqual(cnbc_pre["extChange"], 15.0, places=4)
    self.assertAlmostEqual(cnbc_pre["extChangePct"], 1.5, places=2)
    self.assertEqual(cnbc_pre["extNextTradeDate"], "2026-12-24")

    # 4. Sunday-night Blue Ocean overnight PRE_MKT rolls forward to Monday trading day
    cnbc_sun = _parse_cnbc_extended_quote({
        "code": "0",
        "symbol": "ETHT",
        "curmktstatus": "PRE_MKT",
        "last": "5.51",
        "previous_day_closing": "5.51",
        "last_time": "2026-12-24",
        "ExtendedMktQuote": {
            "type": "PRE_MKT",
            "last": "5.68",
            "last_time": "2026-12-27T20:30:00.000-0500",
        },
    })
    self.assertIsNotNone(cnbc_sun)
    assert cnbc_sun is not None
    self.assertEqual(cnbc_sun["extSession"], "pre")
    self.assertEqual(cnbc_sun["extNextTradeDate"], "2026-12-28")

    # 5. Weekend POST_MKT_PREV dated on latest close day is kept; stale PRE_MKT_PREV on same day is rejected
    cnbc_wknd = _parse_cnbc_extended_quote({
        "code": "0",
        "symbol": "NVDA",
        "curmktstatus": "POST_MKT",
        "last": "140.00",
        "last_time": "2026-12-23",
        "ExtendedMktQuote": {
            "type": "POST_MKT_PREV",
            "last": "139.50",
            "last_time": "2026-12-23T19:59:58.000-0500",
        },
    })
    assert cnbc_wknd is not None
    self.assertEqual(cnbc_wknd["extSession"], "post")
    self.assertAlmostEqual(cnbc_wknd["extPrice"], 139.5, places=4)

    cnbc_stale_pre = _parse_cnbc_extended_quote({
        "code": "0",
        "symbol": "NVDA",
        "curmktstatus": "POST_MKT",
        "last": "140.00",
        "last_time": "2026-12-23",
        "ExtendedMktQuote": {
            "type": "PRE_MKT_PREV",
            "last": "138.00",
            "last_time": "2026-12-23T09:29:50.000-0500",
        },
    })
    assert cnbc_stale_pre is not None
    self.assertNotIn("extSession", cnbc_stale_pre)

    # 6. Regular Market Hours (curmktstatus='REG_MKT'): extended quote ignored!
    cnbc_reg = _parse_cnbc_extended_quote({
        "code": "0",
        "symbol": "NVDA",
        "curmktstatus": "REG_MKT",
        "last": "144.00",
        "last_time": "2026-12-24T11:30:00.000-0500",
        "ExtendedMktQuote": {
            "type": "PRE_MKT_PREV",
            "last": "141.00",
            "last_time": "2026-12-24T09:25:00.000-0500",
        },
    })
    assert cnbc_reg is not None
    self.assertNotIn("extSession", cnbc_reg)
    self.assertTrue(cnbc_reg.get("extClear"))

    # 6b. Post-8PM ET / Weekend CNBC reset: CNBC sets curmktstatus='REG_MKT' with date-only last_time
    #     and POST_MKT_PREV holding the 7:59 PM ET after-hours print -> MUST keep after-hours estimate
    #     when US regular market is closed, and MUST still reject when US regular market is open!
    import datetime as dt
    from zoneinfo import ZoneInfo
    _et = ZoneInfo("America/New_York")
    cnbc_post8pm_payload = {
        "code": "0",
        "symbol": "NVDA",
        "curmktstatus": "REG_MKT",
        "last": "141.85",
        "change": "+0.02",
        "previous_day_closing": "141.85",
        "last_time": "2026-12-28",
        "ExtendedMktQuote": {
            "type": "POST_MKT_PREV",
            "last": "141.81",
            "change": "-0.04",
            "change_pct": "-0.03%",
            "last_time": "2026-12-28T19:59:58.232-0500",
        },
    }
    ts_after_8pm = dt.datetime(2026, 12, 28, 20, 55, tzinfo=_et).timestamp()
    cnbc_after_8pm = _parse_cnbc_extended_quote(cnbc_post8pm_payload, now_ts=ts_after_8pm)
    assert cnbc_after_8pm is not None
    self.assertEqual(cnbc_after_8pm["extSession"], "post")
    self.assertAlmostEqual(cnbc_after_8pm["extPrice"], 141.81, places=4)
    self.assertAlmostEqual(cnbc_after_8pm["extBasePrice"], 141.85, places=4)
    self.assertAlmostEqual(cnbc_after_8pm["prevClose"], 141.83, places=4)  # recovered from rolled-over prevClose!
    self.assertEqual(cnbc_after_8pm["extNextTradeDate"], "2026-12-29")

    ts_next_open = dt.datetime(2026, 12, 29, 10, 0, tzinfo=_et).timestamp()
    cnbc_at_open = _parse_cnbc_extended_quote(cnbc_post8pm_payload, now_ts=ts_next_open)
    assert cnbc_at_open is not None
    self.assertNotIn("extSession", cnbc_at_open)
    self.assertTrue(cnbc_at_open.get("extClear"))

    # 6c. Transient CNBC timeout (no extSession & no extClear on same tradeDate) preserves existing ext*
    #     while extOnly=True updates ext* without corrupting regular-session prevClose/dayGain!
    pos_guard = [{
        "accountId": "ST1", "symbol": "NVDA", "quantity": 100.0, "lastPrice": 141.85,
        "currentValue": 14185.0, "costBasis": 10000.0, "prevClose": 141.83,
        "dayGain": 2.0, "dayGainPct": 0.02, "dayGainSource": "market_quote",
        "marketQuotePrice": 141.85, "quoteTradeDate": "2026-12-28", "isCoreCash": False,
        "asOf": "2026-12-28",
        "extPrice": 141.81, "extBasePrice": 141.85, "extGain": -4.0, "extSession": "post",
        "extDate": "2026-12-28", "extNextTradeDate": "2026-12-29", "extSource": "cnbc",
    }]
    # extOnly update with rolled-over prevClose=141.85 updates extPrice ($142.50) WITHOUT zeroing dayGain ($2.0)!
    enrich_positions_with_quotes(
        pos_guard,
        fetcher=lambda _s: {
            "NVDA": {
                "symbol": "NVDA", "price": 141.85, "prevClose": 141.85, "tradeDate": "2026-12-28",
                "extOnly": True, "extPrice": 142.50, "extBasePrice": 141.85, "extSession": "post",
                "extDate": "2026-12-28", "extNextTradeDate": "2026-12-29", "extSource": "cnbc",
            }
        },
        force=True,
    )
    self.assertAlmostEqual(pos_guard[0]["extPrice"], 142.50, places=2)
    self.assertAlmostEqual(pos_guard[0]["extGain"], 65.0, places=2)
    self.assertAlmostEqual(pos_guard[0]["prevClose"], 141.83, places=2)
    self.assertAlmostEqual(pos_guard[0]["dayGain"], 2.0, places=2)
    # Same-date quote missing CNBC ext fields (transient timeout during extended hours) preserves ext*!
    from unittest import mock as _mock
    with _mock.patch("py.market_quotes.is_us_regular_market_open", return_value=False):
      enrich_positions_with_quotes(
          pos_guard,
          fetcher=lambda _s: {
              "NVDA": {"symbol": "NVDA", "price": 141.85, "prevClose": 141.83, "tradeDate": "2026-12-28"}
          },
          force=True,
      )
    self.assertAlmostEqual(pos_guard[0]["extPrice"], 142.50, places=2)

    # 7. Anti-bad-tick sanity guard rejects 4x extended print
    cnbc_bad = _parse_cnbc_extended_quote({
        "code": "0",
        "symbol": "NVDA",
        "curmktstatus": "POST_MKT",
        "last": "140.00",
        "last_time": "2026-12-23",
        "ExtendedMktQuote": {"type": "POST_MKT", "last": "560.00", "last_time": "2026-12-23T19:55:00.000-0500"},
    })
    assert cnbc_bad is not None
    self.assertNotIn("extSession", cnbc_bad)

    # 8. Enrich both SnapTrade AND broker-CSV positions, then clear stale ext* when regular opens!
    q_post = {"symbol": "NVDA", "price": 140.0, "prevClose": 135.0, "tradeDate": "2026-12-23", **{k: v for k, v in cnbc_post.items() if k.startswith("ext")}}
    q_pre = {"symbol": "VOO", "price": 500.0, "prevClose": 495.0, "tradeDate": "2026-12-23", "extPrice": 497.5, "extBasePrice": 500.0, "extChange": -2.5, "extChangePct": -0.5, "extSession": "pre", "extDate": "2026-12-24", "extNextTradeDate": "2026-12-24", "extSource": "cnbc"}
    q_reg = {"symbol": "NVDA", "price": 144.0, "prevClose": 140.0, "tradeDate": "2026-12-24"}

    positions = [
        {"accountId": "ST1", "symbol": "NVDA", "quantity": 100.0, "lastPrice": 140.0, "currentValue": 14000.0, "costBasis": 10000.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-23"},
        {"accountId": "CSV1", "symbol": "VOO", "quantity": 40.0, "lastPrice": 500.0, "currentValue": 20000.0, "costBasis": 16000.0, "dayGain": 123.45, "dayGainPct": 0.77, "dayGainSource": "broker", "isCoreCash": False, "asOf": "2026-12-23"},
    ]
    n_upd = enrich_positions_with_quotes(positions, fetcher=lambda _s: {"NVDA": q_post, "VOO": q_pre}, force=True)
    self.assertEqual(n_upd, 2)
    self.assertEqual(positions[0]["extSession"], "post")
    self.assertEqual(positions[0]["extSource"], "cnbc")
    self.assertAlmostEqual(positions[0]["extGain"], 280.0, places=2)
    self.assertEqual(positions[1]["extSession"], "pre")
    self.assertAlmostEqual(positions[1]["extGain"], -100.0, places=2)
    self.assertAlmostEqual(positions[1]["dayGain"], 123.45, places=2)
    self.assertEqual(positions[1]["dayGainSource"], "broker")
    self.assertAlmostEqual(positions[0]["currentValue"], 14000.0, places=2)

    n_clr = enrich_positions_with_quotes(positions, fetcher=lambda _s: {"NVDA": q_reg}, force=True)
    self.assertEqual(n_clr, 1)
    self.assertNotIn("extSession", positions[0])
    self.assertNotIn("extGain", positions[0])

  def test_fidelity_delayed_freshness_and_intraday_csv_override(self) -> None:
    """Fidelity institution='delayed' freshness tracking, negative PENDING netting,
    and protecting fresher intraday Fidelity Positions CSV from stale SnapTrade syncs."""
    from py.snaptrade_client import fetch_and_normalize_snaptrade
    from py.state_schema import compute_holdings_signature

    # 1. Mock SnapTrade client returning delayed Fidelity (Akoya) + realtime Schwab
    state = {"fid_settled": False, "fid_sync_ts": "2026-12-24T00:38:15+00:00"}

    class _MockSnapClient:
      base_url = "http://127.0.0.1:1"

      def list_authorizations(self, _u="", _s=""):
        return [
            {
                "id": "conn-fid",
                "brokerage": {"name": "Fidelity", "display_name": "Fidelity"},
                "data_freshness_mode": {"institution": "delayed", "snaptrade": "realtime"},
            },
            {
                "id": "conn-schwab",
                "brokerage": {"name": "Schwab", "display_name": "Schwab"},
                "data_freshness_mode": {"institution": "realtime", "snaptrade": "realtime"},
            },
        ]

      def list_accounts(self, _u="", _s=""):
        return [
            {
                "id": "st-fid-ira",
                "connection_id": "conn-fid",
                "kind": "investment",
                "institution_account_id": "1140838769",
                "masked_account_number": "****1659",
                "display_name": "JING IRA",
                "net_value": {"amount": 110000.0},
                "sync_status": {
                    "positions": state["fid_sync_ts"],
                    "balances": state["fid_sync_ts"],
                    "orders": state["fid_sync_ts"],
                },
            },
            {
                "id": "st-fid-hsa",
                "connection_id": "conn-fid",
                "kind": "investment",
                "institution_account_id": "680852027",
                "masked_account_number": "****2458",
                "display_name": "JING HSA",
                "net_value": {"amount": 50000.0},
                "sync_status": {
                    "positions": state["fid_sync_ts"],
                    "balances": state["fid_sync_ts"],
                    "orders": state["fid_sync_ts"],
                },
            },
            {
                "id": "st-schwab-401k",
                "connection_id": "conn-schwab",
                "kind": "investment",
                "institution_account_id": "999000596",
                "masked_account_number": "****.596",
                "display_name": "401K",
                "net_value": {"amount": 80000.0},
                "sync_status": {
                    "positions": "2026-12-24T18:30:00+00:00",
                    "balances": "2026-12-24T18:30:00+00:00",
                    "orders": "2026-12-24T18:30:00+00:00",
                },
            },
        ]

      def get_account_balances(self, aid, _u="", _s=""):
        if aid == "st-fid-ira":
          return {"net_value": {"amount": 115200.0 if state["fid_settled"] else 110200.0}, "cash": [{"amount": 200.0}]}
        if aid == "st-fid-hsa":
          return {"net_value": {"amount": 50500.0}, "cash": [{"amount": 500.0}]}
        return {"net_value": {"amount": 80000.0}, "cash": [{"amount": 0.0}]}

      def get_account_positions(self, aid, _u="", _s=""):
        if aid == "st-fid-ira":
          if state["fid_settled"]:
            return [
                {"instrument": {"kind": "etf", "symbol": "ETHD", "description": "ProShares UltraShort Ether"}, "units": 2000, "price": 50.0, "cost_basis": 48.0},
                {"instrument": {"kind": "etf", "symbol": "TSLZ", "description": "T-REX 2X Inverse TSLA"}, "units": 1500, "price": 10.0, "cost_basis": 9.5},
            ]
          return [
              {"instrument": {"kind": "etf", "symbol": "ETHT", "description": "ProShares Ultra Ether"}, "units": 20000, "price": 5.5, "cost_basis": 5.2},
          ]
        if aid == "st-fid-hsa":
          return [{"instrument": {"kind": "etf", "symbol": "VOO", "description": "Vanguard S&P 500"}, "units": 100, "price": 500.0, "cost_basis": 450.0}]
        return [{"instrument": {"kind": "etf", "symbol": "ETHD", "description": "ProShares UltraShort Ether"}, "units": 1600, "price": 50.0, "cost_basis": 49.0}]

      def get_account_balance_history(self, _aid, _u="", _s=""):
        return []

      def get_account_orders(self, _aid, _u="", _s=""):
        return []

      def get_account_transactions(self, _aid, _u="", _s=""):
        return []

    vault = empty_vault()
    parsed1 = fetch_and_normalize_snaptrade(_MockSnapClient(), enrich_quotes=False)
    self.assertEqual(parsed1["delayedInstitutions"], ["Fidelity"])
    self.assertEqual(parsed1["institutionFreshness"]["Fidelity"], "delayed")
    self.assertEqual(parsed1["institutionFreshness"]["Charles Schwab"], "realtime")
    self.assertEqual(parsed1["accounts"]["1140838769"]["institutionFreshness"], "delayed")
    self.assertEqual(parsed1["accounts"]["999000596"]["institutionFreshness"], "realtime")
    merge_parsed_into_vault(vault, parsed1)
    snap_date_today = parsed1["asOf"]

    # Confirm initial SnapTrade vault holds stale ETHT on Fidelity JING IRA
    ira_syms_0 = {p["symbol"] for p in vault["positions"] if p["accountId"] == "1140838769" and not p["isCoreCash"]}
    self.assertEqual(ira_syms_0, {"ETHT"})

    # 2. User trades intraday on Fidelity (sells ETHT, buys ETHD & TSLZ) and drops Portfolio_Positions CSV
    #    Includes realistic negative Pending Activity offsetting unsettled SPAXX core cash!
    csv_intraday = f"""Account Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar,Today's Gain/Loss Percent,Total Gain/Loss Dollar,Total Gain/Loss Percent,Percent Of Account,Cost Basis Total,Average Cost Basis,Type
234561659,JING IRA,ETHD,PROSHARES ULTRASHORT ETHER,2000,$50.00,+$1.50,"$100,000.00",+$3000.00,+3.09%,"$4,000.00",+4.17%,86.81%,"$96,000.00",$48.00,Cash
234561659,JING IRA,TSLZ,T-REX 2X INVERSE TSLA,1500,$10.00,+$0.50,"$15,000.00",+$750.00,+5.26%,"$750.00",+5.26%,13.02%,"$14,250.00",$9.50,Cash
234561659,JING IRA,FDIC99367**,FDIC INSURED DEPOSIT,,,--,"$115,200.00",--,--,--,--,100.00%,--,--,Cash
234561659,JING IRA,Pending Activity,Pending Activity,,,--,"-$115,000.00",--,--,--,--,-99.83%,--,--,Cash
234562458,JING HSA,VOO,VANGUARD S&P 500,100,$505.00,+$5.00,"$50,500.00",+$500.00,+1.00%,"$5,500.00",+12.22%,99.02%,"$45,000.00",$450.00,Cash
234562458,JING HSA,FDRXX**,FIDELITY CASH RESERVES,,,--,"$500.00",--,--,--,--,0.98%,--,--,Cash

"Date downloaded {snap_date_today}"
"""
    parsed_csv = parse_positions_csv(csv_intraday, f"Portfolio_Positions_{snap_date_today}.csv")
    # Verify negative Pending Activity (-$115,000) netted cleanly against FDIC99367 (+$115,200) -> $200 net core cash!
    csv_ira_pos = [p for p in parsed_csv["positions"] if p["accountName"] == "JING IRA"]
    self.assertFalse(any(p["symbol"] == "PENDING" for p in csv_ira_pos), csv_ira_pos)
    fdic_row = next(p for p in csv_ira_pos if p["symbol"] == "FDIC99367")
    self.assertTrue(fdic_row["isCoreCash"])
    self.assertAlmostEqual(fdic_row["currentValue"], 200.0, places=2)
    self.assertAlmostEqual(parsed_csv["accounts"][fdic_row["accountId"]]["currentValue"], 115200.0, places=2)

    # Merge CSV into vault: must link cleanly onto existing SnapTrade accounts (NO duplicate accounts!)
    sum_csv = merge_parsed_into_vault(vault, parsed_csv)
    self.assertEqual(len(vault["accounts"]), 3, f"Expected 3 linked accounts (no duplicates), got {list(vault['accounts'].keys())}")
    self.assertEqual(sum_csv["accountsLinked"], 2)
    ira_syms_1 = {p["symbol"] for p in vault["positions"] if p["accountId"] == "1140838769" and not p["isCoreCash"]}
    self.assertEqual(ira_syms_1, {"ETHD", "TSLZ"})
    self.assertEqual(vault["accounts"]["1140838769"]["positionsSource"], "positions_csv")
    self.assertTrue(vault["accounts"]["1140838769"]["csvOverrideChangedHoldings"])
    self.assertFalse(vault["accounts"]["680852027"]["csvOverrideChangedHoldings"])

    # 3. Subsequent stale SnapTrade auto-sync on SAME DAY must NOT clobber ETHD/TSLZ back to ETHT!
    parsed2 = fetch_and_normalize_snaptrade(_MockSnapClient(), enrich_quotes=False)
    sum2 = merge_parsed_into_vault(vault, parsed2)
    self.assertIn("1140838769", sum2["preservedCsvAccounts"])
    self.assertIn("680852027", sum2["preservedCsvAccounts"])
    ira_syms_2 = {p["symbol"] for p in vault["positions"] if p["accountId"] == "1140838769" and not p["isCoreCash"]}
    self.assertEqual(ira_syms_2, {"ETHD", "TSLZ"})
    self.assertAlmostEqual(vault["accounts"]["1140838769"]["currentValue"], 115200.0, places=2)
    # Today's balanceHistory point for JING IRA must still be $115,200 (positions_csv), NOT reverted to $110,200!
    ira_today_bh = [pt for pt in vault["balanceHistory"] if pt["accountId"] == "1140838769" and pt["date"] == snap_date_today]
    self.assertEqual(len(ira_today_bh), 1)
    self.assertAlmostEqual(ira_today_bh[0]["balance"], 115200.0, places=2)
    self.assertEqual(ira_today_bh[0]["source"], "positions_csv")

    # 4. Next calendar day (e.g. Christmas holiday) while Fidelity Akoya STILL hasn't settled ETHT -> ETHD/TSLZ:
    #    - JING IRA (changed holdings) MUST STILL stay protected!
    #    - JING HSA (unchanged holdings) cleanly resumes SnapTrade!
    import datetime as _dt
    next_day = (_dt.date.fromisoformat(snap_date_today) + _dt.timedelta(days=1)).isoformat()
    parsed3 = fetch_and_normalize_snaptrade(_MockSnapClient(), enrich_quotes=False)
    parsed3["asOf"] = next_day
    for a in parsed3["accounts"].values():
      a["asOf"] = next_day
    for p in parsed3["positions"]:
      p["asOf"] = next_day
    sum3 = merge_parsed_into_vault(vault, parsed3)
    self.assertIn("1140838769", sum3["preservedCsvAccounts"])
    self.assertNotIn("680852027", sum3["preservedCsvAccounts"])
    self.assertEqual(vault["accounts"]["680852027"]["positionsSource"], "snaptrade_api")
    self.assertEqual({p["symbol"] for p in vault["positions"] if p["accountId"] == "1140838769" and not p["isCoreCash"]}, {"ETHD", "TSLZ"})

    # 5. Once Fidelity Akoya overnight batch finally settles and returns ETHD/TSLZ, SnapTrade smoothly takes over!
    state["fid_settled"] = True
    state["fid_sync_ts"] = f"{next_day}T06:00:00+00:00"
    parsed4 = fetch_and_normalize_snaptrade(_MockSnapClient(), enrich_quotes=False)
    parsed4["asOf"] = next_day
    for a in parsed4["accounts"].values():
      a["asOf"] = next_day
    for p in parsed4["positions"]:
      p["asOf"] = next_day
    sum4 = merge_parsed_into_vault(vault, parsed4)
    self.assertNotIn("1140838769", sum4["preservedCsvAccounts"])
    self.assertEqual(vault["accounts"]["1140838769"]["positionsSource"], "snaptrade_api")
    self.assertNotIn("csvOverrideSnapSig", vault["accounts"]["1140838769"])
    self.assertEqual(
        vault["accounts"]["1140838769"]["positionsSig"],
        compute_holdings_signature([p for p in vault["positions"] if p["accountId"] == "1140838769"]),
    )

  def test_todays_profit_uses_newer_of_prev_close_and_open_price(self) -> None:
    """Today's profit uses whichever price is newer between yesterday's 4 PM ET close and open time."""
    from py.market_quotes import enrich_positions_with_quotes, reconcile_stale_position_prices

    orders = [
        # 1. Opened TODAY (date-only Schwab timestamp 2026-12-24T00:00:00Z) -> newer than Dec 23 close
        {"id": "o1", "accountId": "A1", "symbol": "ETHD", "action": "BUY", "status": "EXECUTED", "filledQuantity": 1000.0, "executionPrice": 48.24, "timePlaced": "2026-12-24T00:00:00Z", "timeUpdated": "2026-12-24T00:00:00Z"},
        # 2. Opened YESTERDAY AFTER-HOURS (4:30 PM ET = 21:30Z) -> newer than Dec 23 4:00 PM ET close
        {"id": "o2", "accountId": "A1", "symbol": "TSLZ", "action": "BUY", "status": "EXECUTED", "filledQuantity": 1000.0, "executionPrice": 7.91, "timePlaced": "2026-12-23T21:30:00Z", "timeUpdated": "2026-12-23T21:30:00Z"},
        # 3. Opened YESTERDAY REGULAR HOURS (10:30 AM ET = 15:30Z) -> BEFORE Dec 23 4:00 PM ET close (prevClose is newer!)
        {"id": "o3", "accountId": "A1", "symbol": "VOO", "action": "BUY", "status": "EXECUTED", "filledQuantity": 100.0, "executionPrice": 500.0, "timePlaced": "2026-12-23T15:30:00Z", "timeUpdated": "2026-12-23T15:30:00Z"},
        # 4. MIXED: 100 overnight (Dec 21) + 50 bought today (Dec 24 @ $140)
        {"id": "o4a", "accountId": "A1", "symbol": "NVDA", "action": "BUY", "status": "EXECUTED", "filledQuantity": 100.0, "executionPrice": 130.0, "timePlaced": "2026-12-21T15:00:00Z", "timeUpdated": "2026-12-21T15:00:00Z"},
        {"id": "o4b", "accountId": "A1", "symbol": "NVDA", "action": "BUY", "status": "EXECUTED", "filledQuantity": 50.0, "executionPrice": 140.0, "timePlaced": "2026-12-24T15:00:00Z", "timeUpdated": "2026-12-24T15:00:00Z"},
    ]
    positions = [
        {"accountId": "A1", "symbol": "ETHD", "quantity": 1000.0, "lastPrice": 48.89, "currentValue": 48890.0, "costBasis": 48240.0, "avgCost": 48.24, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-24"},
        {"accountId": "A1", "symbol": "TSLZ", "quantity": 1000.0, "lastPrice": 7.965, "currentValue": 7965.0, "costBasis": 7910.0, "avgCost": 7.91, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-24"},
        {"accountId": "A1", "symbol": "VOO", "quantity": 100.0, "lastPrice": 510.0, "currentValue": 51000.0, "costBasis": 50000.0, "avgCost": 500.0, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-24"},
        {"accountId": "A1", "symbol": "NVDA", "quantity": 150.0, "lastPrice": 142.0, "currentValue": 21300.0, "costBasis": 20000.0, "avgCost": 133.3333, "dayGain": 0.0, "dayGainPct": 0.0, "isCoreCash": False, "asOf": "2026-12-24"},
    ]
    quotes = {
        "ETHD": {"symbol": "ETHD", "price": 48.89, "prevClose": 52.38, "tradeDate": "2026-12-24", "prevDate": None},
        "TSLZ": {"symbol": "TSLZ", "price": 7.965, "prevClose": 7.94, "tradeDate": "2026-12-24", "prevDate": None},
        "VOO": {"symbol": "VOO", "price": 510.0, "prevClose": 505.0, "tradeDate": "2026-12-24", "prevDate": None},
        "NVDA": {"symbol": "NVDA", "price": 142.0, "prevClose": 135.0, "tradeDate": "2026-12-24", "prevDate": None},
    }
    n = enrich_positions_with_quotes(positions, orders=orders, fetcher=lambda _s: quotes, force=True)
    self.assertEqual(n, 4)
    by_sym = {p["symbol"]: p for p in positions}
    # ETHD (opened today @ $48.24 -> cur $48.89): +$650.00 (NOT -$3,490 vs $52.38!)
    self.assertAlmostEqual(by_sym["ETHD"]["dayGain"], 650.0, places=2)
    self.assertAlmostEqual(by_sym["ETHD"]["todayBuyQty"], 1000.0, places=4)
    # TSLZ (opened yesterday 4:30 PM ET after-hours @ $7.91 -> cur $7.965): +$55.00 (NOT +$25 vs $7.94!)
    self.assertAlmostEqual(by_sym["TSLZ"]["dayGain"], 55.0, places=2)
    self.assertAlmostEqual(by_sym["TSLZ"]["todayBuyQty"], 1000.0, places=4)
    # VOO (opened yesterday 10:30 AM ET before 4 PM close -> prevClose $505 is newer -> cur $510): +$500.00!
    self.assertAlmostEqual(by_sym["VOO"]["dayGain"], 500.0, places=2)
    self.assertNotIn("todayBuyQty", by_sym["VOO"])
    # NVDA (100 overnight vs $135 -> +$700; 50 today vs $140 -> +$100): total +$800.00!
    self.assertAlmostEqual(by_sym["NVDA"]["dayGain"], 800.0, places=2)
    self.assertAlmostEqual(by_sym["NVDA"]["todayBuyQty"], 50.0, places=4)

    # Next day pre-market roll (asOf = 2026-12-25, prior close already on 2026-12-24):
    # stale todayBuyQty from Dec 24 must be cleared so ETHD rolls cleanly to $0.00!
    accts = {"A1": {"id": "A1", "snapTradeId": "st1", "currentValue": 129155.0, "investedValue": 129155.0, "cashValue": 0.0, "totalGain": 3005.0, "asOf": "2026-12-25"}}
    for p in positions:
      p["asOf"] = "2026-12-25"
    bh = [
        {"date": "2026-12-24", "accountId": "A1", "balance": 129155.0, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-25", "accountId": "A1", "balance": 129155.0, "source": "snaptrade_api"},
    ]
    reconcile_stale_position_prices(accts, positions, bh, orders=orders)
    self.assertAlmostEqual(by_sym["ETHD"]["dayGain"], 0.0, places=2)
    self.assertAlmostEqual(by_sym["ETHD"]["prevClose"], 48.89, places=4)
    self.assertNotIn("todayBuyQty", by_sym["ETHD"])

  def test_bofa_dual_sync_snaptrade_plaid_no_double_counting_and_auto_heal(self) -> None:
    """Bank of America synced via both Plaid and SnapTrade in either order never double-counts
    Net Worth, and already-duplicated vaults (e.g. Android) auto-heal losslessly on load."""
    from py.fidelity_parser import deduplicate_cross_provider_accounts
    from py.server import VaultStore

    def _plaid_payload(bal_5753: float = 18604.07) -> dict:
      return {
          "kind": "plaid_api",
          "filename": "Plaid Sync (2026-12-27)",
          "sha256": f"plaid_{bal_5753}",
          "sizeBytes": 0,
          "asOf": "2026-12-27",
          "accounts": {
              "PLAID_CHK5753": {"id": "PLAID_CHK5753", "plaidAccountId": "p_5753", "plaidItemId": "it_boa", "number": "5753", "last4": "5753", "maskedNumber": "•••5753", "name": "Adv Plus Banking - 5753", "type": "Checking", "taxBucket": "cash", "institution": "Bank of America", "currentValue": bal_5753, "cashValue": bal_5753, "investedValue": 0.0, "costBasis": 0.0, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27", "txSyncPending": False},
              "PLAID_CHK2379": {"id": "PLAID_CHK2379", "plaidAccountId": "p_2379", "plaidItemId": "it_boa", "number": "2379", "last4": "2379", "maskedNumber": "•••2379", "name": "Adv Plus Banking - 2379", "type": "Checking", "taxBucket": "cash", "institution": "Bank of America", "currentValue": 2501.81, "cashValue": 2501.81, "investedValue": 0.0, "costBasis": 0.0, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27", "txSyncPending": False},
              "PLAID_SAV0251": {"id": "PLAID_SAV0251", "plaidAccountId": "p_0251", "plaidItemId": "it_boa", "number": "0251", "last4": "0251", "maskedNumber": "•••0251", "name": "Advantage Savings - 0251", "type": "Savings", "taxBucket": "cash", "institution": "Bank of America", "currentValue": 184.65, "cashValue": 184.65, "investedValue": 0.0, "costBasis": 0.0, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27", "txSyncPending": False},
              "PLAID_CC6618": {"id": "PLAID_CC6618", "plaidAccountId": "p_6618", "plaidItemId": "it_boa", "number": "6618", "last4": "6618", "maskedNumber": "•••6618", "name": "Customized Cash Rewards Visa Signature - 6618", "type": "Credit Card", "taxBucket": "liability", "institution": "Bank of America", "currentValue": -3702.09, "cashValue": -3702.09, "investedValue": 0.0, "costBasis": 0.0, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27", "txSyncPending": False},
          },
          "transactions": [
              {"id": "plaid_tx1", "date": "2026-12-26", "settlementDate": "2026-12-26", "accountId": "PLAID_CC6618", "accountName": "Customized Cash Rewards Visa Signature - 6618", "action": "Costco", "category": "spending", "isSweep": False, "isOption": False, "symbol": "", "description": "COSTCO WHSE", "quantity": 0.0, "price": 0.0, "commission": 0.0, "fees": 0.0, "accruedInterest": 0.0, "amount": -125.50, "cashBalance": None, "accountTypeFlag": "Plaid", "empowerCategory": "Groceries"},
          ],
          "balanceHistory": [
              {"date": "2026-12-26", "accountId": "PLAID_CHK5753", "balance": bal_5753, "source": "plaid_api"},
              {"date": "2026-12-27", "accountId": "PLAID_CHK5753", "balance": bal_5753, "cash": bal_5753, "invested": 0.0, "source": "plaid_api"},
              {"date": "2026-12-27", "accountId": "PLAID_CHK2379", "balance": 2501.81, "cash": 2501.81, "invested": 0.0, "source": "plaid_api"},
              {"date": "2026-12-27", "accountId": "PLAID_SAV0251", "balance": 184.65, "cash": 184.65, "invested": 0.0, "source": "plaid_api"},
              {"date": "2026-12-27", "accountId": "PLAID_CC6618", "balance": -3702.09, "cash": -3702.09, "invested": 0.0, "source": "plaid_api"},
          ],
      }

    def _snap_payload(include_citi_5753: bool = False) -> dict:
      accts = {
          "B46B061B3A61C429": {"id": "B46B061B3A61C429", "snapTradeId": "st_5753", "snapKind": "deposit", "txSyncPending": True, "number": "b46b061b3a61c429", "maskedNumber": "****5753", "name": "Adv Plus Banking- 5753", "type": "Cash & Banking", "taxBucket": "cash", "institution": "Bank of America", "currentValue": 18604.07, "cashValue": 18604.07, "investedValue": 0.0, "costBasis": 18604.07, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27"},
          "BBAD94733D471A81": {"id": "BBAD94733D471A81", "snapTradeId": "st_2379", "snapKind": "deposit", "txSyncPending": True, "number": "bbad94733d471a81", "maskedNumber": "****2379", "name": "Adv Plus Banking- 2379", "type": "Cash & Banking", "taxBucket": "cash", "institution": "Bank of America", "currentValue": 2501.81, "cashValue": 2501.81, "investedValue": 0.0, "costBasis": 2501.81, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27"},
          "616819884BAEBB08": {"id": "616819884BAEBB08", "snapTradeId": "st_0251", "snapKind": "deposit", "txSyncPending": True, "number": "616819884baebb08", "maskedNumber": "****0251", "name": "Advantage Savings- 0251", "type": "Cash & Banking", "taxBucket": "cash", "institution": "Bank of America", "currentValue": 184.65, "cashValue": 184.65, "investedValue": 0.0, "costBasis": 184.65, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27"},
          "BFB2A260FAE23636": {"id": "BFB2A260FAE23636", "snapTradeId": "st_6618", "snapKind": "line_of_credit", "txSyncPending": True, "number": "bfb2a260fae23636", "maskedNumber": "****6618", "name": "Customized Cash Rewards Visa Signature- 6618", "type": "Credit Card", "taxBucket": "liability", "institution": "Bank of America", "currentValue": -3702.09, "cashValue": 0.0, "investedValue": 0.0, "costBasis": 0.0, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27"},
          "FID_IRA_1659": {"id": "FID_IRA_1659", "snapTradeId": "st_fid", "snapKind": "investment", "txSyncPending": False, "number": "1140838769", "maskedNumber": "****1659", "name": "JING IRA", "type": "Traditional IRA", "taxBucket": "tax_deferred", "institution": "Fidelity", "currentValue": 100000.0, "cashValue": 0.0, "investedValue": 100000.0, "costBasis": 90000.0, "dayGain": 0.0, "totalGain": 10000.0, "asOf": "2026-12-27"},
      }
      if include_citi_5753:
        accts["CITI_CD_5753"] = {"id": "CITI_CD_5753", "snapTradeId": "st_citi_5753", "snapKind": "deposit", "txSyncPending": False, "number": "citi5753", "maskedNumber": "****5753", "name": "Citi CD - 5753", "type": "Certificate of Deposit", "taxBucket": "cash", "institution": "Citi", "currentValue": 50000.0, "cashValue": 50000.0, "investedValue": 0.0, "costBasis": 50000.0, "dayGain": 0.0, "totalGain": 0.0, "asOf": "2026-12-27"}
      return {
          "kind": "snaptrade_api",
          "filename": "SnapTrade Sync (2026-12-27)",
          "sha256": f"st_{include_citi_5753}",
          "sizeBytes": 0,
          "asOf": "2026-12-27",
          "accounts": accts,
          "positions": [
              {"accountId": "B46B061B3A61C429", "accountName": "Adv Plus Banking- 5753", "symbol": "CASH", "description": "Bank of America Deposit Balance", "quantity": 18604.07, "lastPrice": 1.0, "currentValue": 18604.07, "costBasis": 18604.07, "avgCost": 1.0, "dayGain": 0.0, "dayGainPct": 0.0, "totalGain": 0.0, "totalGainPct": 0.0, "assetClass": "Cash & Core", "isCoreCash": True, "asOf": "2026-12-27"},
          ],
          "transactions": [],
          "orders": [],
          "balanceHistory": [
              {"date": "2026-12-27", "accountId": aid, "balance": a["currentValue"], "cash": a["cashValue"], "invested": a["investedValue"], "source": "snaptrade_api"}
              for aid, a in accts.items()
          ],
      }

    # Scenario A: Plaid syncs FIRST -> SnapTrade syncs SECOND (Android fresh setup order!)
    v_a = empty_vault()
    merge_parsed_into_vault(v_a, _plaid_payload())
    sum_st = merge_parsed_into_vault(v_a, _snap_payload())
    self.assertEqual(len(v_a["accounts"]), 5, f"Expected 5 unique accounts, got {list(v_a['accounts'].keys())}")
    self.assertEqual(sum_st["accountsLinked"], 4)
    tot_a = round(sum(a["currentValue"] for a in v_a["accounts"].values()), 2)
    self.assertAlmostEqual(tot_a, 117588.44, places=2)
    # Every BofA account carries BOTH snapTradeId and plaidAccountId, and keeps txSyncPending=False
    for aid in ("PLAID_CHK5753", "PLAID_CHK2379", "PLAID_SAV0251", "PLAID_CC6618"):
      self.assertTrue(v_a["accounts"][aid].get("snapTradeId"), aid)
      self.assertTrue(v_a["accounts"][aid].get("plaidAccountId"), aid)
      self.assertFalse(v_a["accounts"][aid].get("txSyncPending"), aid)
    # Re-syncing both again stays idempotent at 5 accounts and 5 today balanceHistory points
    merge_parsed_into_vault(v_a, _snap_payload())
    merge_parsed_into_vault(v_a, _plaid_payload(bal_5753=19100.00))
    self.assertEqual(len(v_a["accounts"]), 5)
    self.assertAlmostEqual(v_a["accounts"]["PLAID_CHK5753"]["currentValue"], 19100.00, places=2)
    today_bh_a = [pt for pt in v_a["balanceHistory"] if pt["date"] == "2026-12-27"]
    self.assertEqual(len(today_bh_a), 5)
    # Synthetic CASH position on linked deposit account tracks updated Plaid balance too!
    cash_pos = [p for p in v_a["positions"] if p["accountId"] == "PLAID_CHK5753"]
    self.assertEqual(len(cash_pos), 1)
    self.assertAlmostEqual(cash_pos[0]["currentValue"], 19100.00, places=2)

    # Scenario B: SnapTrade syncs FIRST (with Citi CD also ending in 5753!) -> Plaid syncs SECOND
    v_b = empty_vault()
    merge_parsed_into_vault(v_b, _snap_payload(include_citi_5753=True))
    sum_pl = merge_parsed_into_vault(v_b, _plaid_payload(bal_5753=19000.00))
    self.assertEqual(len(v_b["accounts"]), 6)
    self.assertEqual(sum_pl["accountsLinked"], 4)
    # Plaid BofA 5753 must link onto BofA 5753, NEVER Citi 5753!
    self.assertEqual(v_b["accounts"]["B46B061B3A61C429"]["plaidAccountId"], "p_5753")
    self.assertIsNone(v_b["accounts"]["CITI_CD_5753"].get("plaidAccountId"))
    self.assertAlmostEqual(v_b["accounts"]["CITI_CD_5753"]["currentValue"], 50000.0, places=2)
    tot_b = round(sum(a["currentValue"] for a in v_b["accounts"].values()), 2)
    self.assertAlmostEqual(tot_b, 167984.37, places=2)

    # Scenario C: Already-duplicated Android vault.json on disk auto-heals on VaultStore load!
    dup_vault = empty_vault()
    sp = _snap_payload()
    pp = _plaid_payload(bal_5753=18900.00)
    # Inject both sets of BofA accounts directly (simulating pre-fix duplicated Android vault!)
    dup_vault["accounts"].update(sp["accounts"])
    dup_vault["accounts"].update(pp["accounts"])
    dup_vault["positions"] = list(sp["positions"])
    dup_vault["transactions"] = list(pp["transactions"])
    dup_vault["balanceHistory"] = list(sp["balanceHistory"]) + list(pp["balanceHistory"])
    dup_vault["positionSnapshots"] = [{
        "key": "2026-12-27|all",
        "date": "2026-12-27",
        "accounts": {aid: a["currentValue"] for aid, a in dup_vault["accounts"].items()},
        "totalValue": round(sum(a["currentValue"] for a in dup_vault["accounts"].values()), 2),
    }]
    dup_vault["settings"]["spendingAccountSelection"] = {"Bank of America": ["PLAID_CC6618"]}
    self.assertEqual(len(dup_vault["accounts"]), 9)
    self.assertAlmostEqual(sum(a["currentValue"] for a in dup_vault["accounts"].values()), 135472.81, places=2)

    with tempfile.TemporaryDirectory() as td:
      vp = Path(td) / "vault.json"
      vp.write_text(json.dumps(dup_vault), encoding="utf-8")
      store = VaultStore(vp)
      _, healed = store.snapshot()
      self.assertEqual(len(healed["accounts"]), 5, list(healed["accounts"].keys()))
      healed_nw = round(sum(a["currentValue"] for a in healed["accounts"].values()), 2)
      # 100000 + 18900 (newer/live Plaid) + 2501.81 + 184.65 - 3702.09 = 117884.37
      self.assertAlmostEqual(healed_nw, 117884.37, places=2)
      # Plaid tx remapped cleanly onto surviving SnapTrade CC account & spending selection updated!
      self.assertEqual(len(healed["transactions"]), 1)
      self.assertEqual(healed["transactions"][0]["accountId"], "BFB2A260FAE23636")
      self.assertEqual(healed["settings"]["spendingAccountSelection"]["Bank of America"], ["BFB2A260FAE23636"])
      # positionSnapshots deduplicated too
      self.assertEqual(len(healed["positionSnapshots"][0]["accounts"]), 5)
      # Second run is 100% idempotent
      self.assertEqual(deduplicate_cross_provider_accounts(healed), 0)

  def test_full_backup_export_restore_and_android_release_signing(self) -> None:
    """Full device backup/restore preserves Vault + SnapTrade + Plaid (0600), blocks cross-origin,
    and Android CI/Gradle enforce consistent release signing for in-place upgrades."""
    with tempfile.TemporaryDirectory() as td:
      tpath = Path(td)
      # 1. Source server with vault + SnapTrade config + Plaid config
      src_dir = tpath / "src_dev"
      src_dir.mkdir()
      st_cfg_path = src_dir / "snaptrade_config.json"
      st_cfg_path.write_text(json.dumps({
          "authMode": "personal",
          "clientId": "CID-TEST-123",
          "consumerKey": "SUPER-SECRET-CKEY",
          "verified": True,
          "autoSyncMarketOpenMinutes": 30,
          "autoSyncMarketClosedMinutes": 120,
      }), encoding="utf-8")
      pl_cfg_path = src_dir / "plaid_config.json"
      pl_cfg_path.write_text(json.dumps({
          "env": "production",
          "clientId": "PLAID-CID-456",
          "secret": "PLAID-SUPER-SECRET",
          "autoSyncHours": 6,
          "items": [{
              "itemId": "item_boa_1",
              "institutionName": "Bank of America",
              "accessToken": "access-production-secret-tok",
              "accounts": [{"id": "PLAID_A1", "name": "Adv Plus Banking - 5753", "mask": "5753"}],
          }],
      }), encoding="utf-8")
      src_vault = empty_vault()
      src_vault["accounts"]["FID1"] = {
          "id": "FID1", "name": "JING IRA", "institution": "Fidelity",
          "type": "Traditional IRA", "taxBucket": "tax_deferred",
          "currentValue": 250000.0, "asOf": "2026-12-27",
      }
      (src_dir / "vault.json").write_text(json.dumps(src_vault), encoding="utf-8")

      srv1 = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=src_dir / "vault.json", imports_dir=src_dir / "imports",
          archive_dir=src_dir / "archive", snaptrade_config_path=st_cfg_path,
          plaid_config_path=pl_cfg_path, fed_cache_path=src_dir / "fed.json",
      )
      t1 = threading.Thread(target=srv1.serve_forever, daemon=True)
      t1.start()
      port1 = srv1.server_address[1]
      try:
        # Cross-origin POST /api/backup/export must be forbidden (HTTP 403)
        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{port1}/api/backup/export",
            data=b"{}",
            headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
          urllib.request.urlopen(bad_req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

        # Local POST /api/backup/export succeeds and captures vault + SnapTrade + Plaid
        ok_req = urllib.request.Request(
            f"http://127.0.0.1:{port1}/api/backup/export",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(ok_req, timeout=5) as resp:
          exp = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(exp["ok"])
        bundle = exp["backup"]
        self.assertEqual(bundle["bundleType"], "mynetworth_full_backup_v1")
        self.assertEqual(bundle["vault"]["accounts"]["FID1"]["currentValue"], 250000.0)
        self.assertEqual(bundle["snaptradeConfig"]["consumerKey"], "SUPER-SECRET-CKEY")
        self.assertEqual(bundle["plaidConfig"]["items"][0]["accessToken"], "access-production-secret-tok")
      finally:
        srv1.shutdown()
        srv1.server_close()

      # 2. Fresh target server (simulating newly installed Android APK) restores full bundle in 1 call!
      dst_dir = tpath / "dst_dev"
      dst_dir.mkdir()
      dst_st = dst_dir / "snaptrade_config.json"
      dst_pl = dst_dir / "plaid_config.json"
      srv2 = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=dst_dir / "vault.json", imports_dir=dst_dir / "imports",
          archive_dir=dst_dir / "archive", snaptrade_config_path=dst_st,
          plaid_config_path=dst_pl, fed_cache_path=dst_dir / "fed.json",
      )
      t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
      t2.start()
      port2 = srv2.server_address[1]
      try:
        rst_req = urllib.request.Request(
            f"http://127.0.0.1:{port2}/api/backup/restore",
            data=json.dumps(bundle).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(rst_req, timeout=5) as resp:
          rst = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(rst["ok"])
        self.assertTrue(rst["restoredVault"])
        self.assertTrue(rst["restoredSnapTrade"])
        self.assertTrue(rst["restoredPlaid"])
        self.assertEqual(rst["vault"]["accounts"]["FID1"]["currentValue"], 250000.0)
        self.assertTrue(rst["snaptrade"]["registered"])
        self.assertEqual(rst["snaptrade"]["autoSyncMarketOpenMinutes"], 30)
        self.assertTrue(rst["plaid"]["configured"])
        self.assertEqual(rst["plaid"]["linkedItemsCount"], 1)
        # Verify secrets are NEVER echoed in public status payloads & files are 0600 on disk
        self.assertNotIn("SUPER-SECRET-CKEY", json.dumps(rst["snaptrade"]))
        self.assertNotIn("PLAID-SUPER-SECRET", json.dumps(rst["plaid"]))
        self.assertNotIn("access-production-secret-tok", json.dumps(rst["plaid"]))
        self.assertEqual(stat.S_IMODE(os.stat(dst_st).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(dst_pl).st_mode), 0o600)
      finally:
        srv2.shutdown()
        srv2.server_close()

    # 3. Verify Android release signing wiring in CI workflow and Gradle build script
    wf_txt = (ROOT / ".github" / "workflows" / "android-apk.yml").read_text(encoding="utf-8")
    self.assertIn("ANDROID_KEYSTORE_BASE64", wf_txt)
    self.assertIn("assembleRelease", wf_txt)
    self.assertIn("keytool -printcert -jarfile dist-apk/MyNetWorth.apk", wf_txt)
    gradle_txt = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    self.assertIn('signingConfigs.getByName("release")', gradle_txt)

  def test_standalone_desktop_app_launcher_lifecycle_and_installer(self) -> None:
    """Standalone desktop app starts embedded engine, enforces single-instance reuse,
    builds clean Chrome --app command, shuts down cleanly, and installs Linux/macOS shortcuts."""
    from desktop.install_desktop_launcher import install_linux, install_macos, uninstall_linux
    from py.desktop_app import (
        DesktopAppSession,
        build_app_browser_cmd,
        is_server_healthy,
        launch_desktop_window,
    )

    with tempfile.TemporaryDirectory() as td:
      tpath = Path(td)
      rt_dir = tpath / "runtime"
      sess1 = DesktopAppSession(
          preferred_port=0,
          html_path=ROOT / "networth_dashboard.html",
          vault_path=tpath / "vault.json",
          snaptrade_config_path=tpath / "snaptrade_config.json",
          plaid_config_path=tpath / "plaid_config.json",
          imports_dir=tpath / "imports",
          archive_dir=tpath / "archive",
          runtime_dir=rt_dir,
          quote_fetcher=None,
          start_background_jobs=False,
      )
      url1 = sess1.start()
      try:
        self.assertFalse(sess1.reused_existing)
        self.assertTrue(is_server_healthy(url1))
        self.assertTrue((rt_dir / "desktop_instance.json").is_file())

        # Second launcher sees running instance and reuses it without spawning a duplicate engine
        sess2 = DesktopAppSession(
            preferred_port=0,
            html_path=ROOT / "networth_dashboard.html",
            vault_path=tpath / "vault.json",
            snaptrade_config_path=tpath / "snaptrade_config.json",
            plaid_config_path=tpath / "plaid_config.json",
            imports_dir=tpath / "imports",
            archive_dir=tpath / "archive",
            runtime_dir=rt_dir,
            quote_fetcher=None,
            start_background_jobs=False,
        )
        url2 = sess2.start()
        self.assertTrue(sess2.reused_existing)
        self.assertEqual(url2, url1)

        # Verify Chrome --app window launch command & clean wait_for_close behavior
        from py.desktop_app import APP_PROFILE_NAME, APP_WM_CLASS, compute_app_window_url
        import urllib.request

        app_url1 = compute_app_window_url(url1)
        self.assertTrue(app_url1.endswith("/mynetworth"))
        self.assertTrue(is_server_healthy(app_url1, timeout=1.0))
        with urllib.request.urlopen(app_url1, timeout=2.0) as resp:
          self.assertEqual(resp.status, 200)
          self.assertIn("MyNetWorth", resp.read().decode("utf-8", errors="ignore"))

        captured: dict[str, object] = {}

        class _FakeProc:
          def wait(self):
            captured["waited"] = True
            return 0

        def _fake_popen(cmd, **_kw):
          captured["cmd"] = list(cmd)
          return _FakeProc()

        prof_dir = tpath / "browser-profile"
        mode, rc = launch_desktop_window(
            url1,
            profile_dir=prof_dir,
            browser_finder=lambda: "/usr/bin/google-chrome",
            popen_fn=_fake_popen,
            wait_for_close=True,
        )
        self.assertEqual(mode, "chrome_app")
        self.assertEqual(rc, 0)
        self.assertTrue(captured.get("waited"))
        cmd = captured["cmd"]
        self.assertEqual(cmd, build_app_browser_cmd("/usr/bin/google-chrome", url1, prof_dir))
        self.assertIn(f"--app={app_url1}", cmd)
        self.assertIn(f"--profile-directory={APP_PROFILE_NAME}", cmd)
        self.assertIn(f"--class={APP_WM_CLASS}", cmd)
        self.assertTrue(prof_dir.is_dir())
      finally:
        sess1.stop()

      # After stop(), server is cleanly down and runtime instance file removed
      self.assertFalse(is_server_healthy(url1, timeout=0.3))
      self.assertFalse((rt_dir / "desktop_instance.json").exists())

      # Verify Linux & macOS shortcut installers in isolated fake HOME
      fake_home = tpath / "home"
      (fake_home / "Desktop").mkdir(parents=True)
      res_lin = install_linux(home_dir=fake_home, python_bin="/usr/bin/python3")
      self.assertTrue(Path(res_lin["icon"]).is_file())
      self.assertTrue(Path(res_lin["appMenu"]).is_file())
      self.assertTrue(Path(res_lin["desktopShortcut"]).is_file())
      desk_txt = Path(res_lin["appMenu"]).read_text(encoding="utf-8")
      self.assertIn("Name=MyNetWorth", desk_txt)
      self.assertIn("Terminal=false", desk_txt)
      self.assertIn(f"StartupWMClass={APP_WM_CLASS}", desk_txt)
      self.assertIn("mynetworth_app.py", desk_txt)
      removed = uninstall_linux(home_dir=fake_home)
      self.assertEqual(len(removed), 3)

      res_mac = install_macos(home_dir=fake_home, python_bin="/usr/bin/python3")
      self.assertTrue((Path(res_mac["appBundle"]) / "Contents" / "MacOS" / "MyNetWorth").is_file())

  def test_trading_analysis_metrics_networth_risk_and_pluggable_ai_providers(self) -> None:
    """Verify full-history carry-in FIFO trading metrics, Total Net Worth risk ratios,
    dollar anonymization, all 6 pluggable AI providers, server endpoints, and AI backup/restore."""
    import datetime as dt
    import os
    import stat
    import subprocess
    import threading
    import urllib.request
    from py.ai_client import invoke_ai_provider
    from py.server import create_server
    from py.state_schema import empty_vault
    from py.trading_analysis import (
        build_ai_report_translation_prompt,
        build_ai_trading_prompt,
        compute_trading_analysis_metrics,
        resolve_analysis_period,
    )

    # 1. Period resolution accuracy
    ref_today = dt.date(2026, 12, 27)
    self.assertEqual(resolve_analysis_period("1M", today=ref_today)[:2], ("2026-11-27", "2026-12-27"))
    self.assertEqual(resolve_analysis_period("PREV_M", today=ref_today)[:2], ("2026-11-01", "2026-11-30"))
    self.assertEqual(resolve_analysis_period("PREV_Q", today=ref_today)[:2], ("2026-07-01", "2026-09-30"))
    self.assertEqual(resolve_analysis_period("PREV_Y", today=ref_today)[:2], ("2025-01-01", "2025-12-31"))
    self.assertEqual(resolve_analysis_period("CUSTOM", start_date="2026-10-15", end_date="2026-10-01", today=ref_today)[:2], ("2026-10-01", "2026-10-15"))

    # 2. Construct realistic $2,000,000 Total Net Worth vault with carry-in FIFO lot,
    #    leveraged/inverse ETF flips (ETHT -> ETHD), revenge trade size-up, and tax buckets
    v = empty_vault()
    v["accounts"] = {
        "FID_IRA": {
            "id": "FID_IRA", "name": "JING IRA", "institution": "Fidelity",
            "type": "IRA", "taxBucket": "tax_deferred", "currentValue": 1200000.0,
            "cashValue": 100000.0, "investedValue": 1100000.0, "asOf": "2026-12-27",
        },
        "FID_TAX": {
            "id": "FID_TAX", "name": "Individual Brokerage", "institution": "Fidelity",
            "type": "Brokerage", "taxBucket": "taxable", "currentValue": 600000.0,
            "cashValue": 50000.0, "investedValue": 550000.0, "asOf": "2026-12-27",
        },
        "BOA_CHK": {
            "id": "BOA_CHK", "name": "BoA Checking", "institution": "Bank of America",
            "type": "Cash & Banking", "taxBucket": "cash", "currentValue": 200000.0,
            "cashValue": 200000.0, "investedValue": 0.0, "asOf": "2026-12-27",
        },
    }
    v["positions"] = [
        {"accountId": "FID_IRA", "symbol": "VOO", "description": "Vanguard S&P 500 ETF", "quantity": 1500, "lastPrice": 500.0, "currentValue": 750000.0, "isCoreCash": False},
        {"accountId": "FID_IRA", "symbol": "ETHD", "description": "ProShares UltraShort Ether -2x", "quantity": 7000, "lastPrice": 50.0, "currentValue": 350000.0, "isCoreCash": False},
        {"accountId": "FID_TAX", "symbol": "TQQQ", "description": "ProShares UltraPro QQQ 3x", "quantity": 5500, "lastPrice": 100.0, "currentValue": 550000.0, "isCoreCash": False},
    ]
    v["balanceHistory"] = [
        {"date": "2026-11-27", "accountId": "FID_IRA", "balance": 1180000.0},
        {"date": "2026-11-27", "accountId": "FID_TAX", "balance": 590000.0},
        {"date": "2026-11-27", "accountId": "BOA_CHK", "balance": 200000.0},
        {"date": "2026-12-10", "accountId": "FID_IRA", "balance": 1100000.0},
        {"date": "2026-12-10", "accountId": "FID_TAX", "balance": 520000.0},
        {"date": "2026-12-10", "accountId": "BOA_CHK", "balance": 200000.0},
        {"date": "2026-12-27", "accountId": "FID_IRA", "balance": 1200000.0},
        {"date": "2026-12-27", "accountId": "FID_TAX", "balance": 600000.0},
        {"date": "2026-12-27", "accountId": "BOA_CHK", "balance": 200000.0},
    ]
    v["transactions"] = [
        # Carry-in lot opened BEFORE 1M window (Nov 10) and sold INSIDE 1M window (Dec 02) -> +$25,000
        {"id": "tx01", "date": "2026-11-10", "accountId": "FID_IRA", "symbol": "NVDA", "description": "NVIDIA", "category": "trade_buy", "quantity": 1000, "price": 125.0, "amount": -125000.0, "fees": 0.0, "commission": 0.0},
        {"id": "tx02", "date": "2026-12-02", "accountId": "FID_IRA", "symbol": "NVDA", "description": "NVIDIA", "category": "trade_sell", "quantity": -1000, "price": 150.0, "amount": 150000.0, "fees": 5.0, "commission": 0.0},
        # ETHT 2x bull loss held 8 days -> -$20,000, followed by same-day ETHD 2x bear flip + bigger size-up -> +$30,000
        {"id": "tx03", "date": "2026-12-05", "accountId": "FID_IRA", "symbol": "ETHT", "description": "2x Ether ETF", "category": "trade_buy", "quantity": 10000, "price": 10.0, "amount": -100000.0, "fees": 0.0, "commission": 0.0},
        {"id": "tx04", "date": "2026-12-13", "accountId": "FID_IRA", "symbol": "ETHT", "description": "2x Ether ETF", "category": "trade_sell", "quantity": -10000, "price": 8.0, "amount": 80000.0, "fees": 2.0, "commission": 0.0},
        # Same-day revenge re-entry in ETHT (larger size $120k) + flip into ETHD
        {"id": "tx05", "date": "2026-12-13", "accountId": "FID_IRA", "symbol": "ETHT", "description": "2x Ether ETF", "category": "trade_buy", "quantity": 15000, "price": 8.0, "amount": -120000.0, "fees": 0.0, "commission": 0.0},
        {"id": "tx06", "date": "2026-12-14", "accountId": "FID_IRA", "symbol": "ETHT", "description": "2x Ether ETF", "category": "trade_sell", "quantity": -15000, "price": 7.5, "amount": 112500.0, "fees": 2.0, "commission": 0.0},
        {"id": "tx07", "date": "2026-12-14", "accountId": "FID_IRA", "symbol": "ETHD", "description": "ProShares UltraShort Ether", "category": "trade_buy", "quantity": 3000, "price": 50.0, "amount": -150000.0, "fees": 0.0, "commission": 0.0},
        {"id": "tx08", "date": "2026-12-16", "accountId": "FID_IRA", "symbol": "ETHD", "description": "ProShares UltraShort Ether", "category": "trade_sell", "quantity": -3000, "price": 60.0, "amount": 180000.0, "fees": 3.0, "commission": 0.0},
        # Taxable account trade in TQQQ (3x) -> +$10,000
        {"id": "tx09", "date": "2026-12-18", "accountId": "FID_TAX", "symbol": "TQQQ", "description": "ProShares UltraPro QQQ", "category": "trade_buy", "quantity": 1000, "price": 90.0, "amount": -90000.0, "fees": 0.0, "commission": 0.0},
        {"id": "tx10", "date": "2026-12-20", "accountId": "FID_TAX", "symbol": "TQQQ", "description": "ProShares UltraPro QQQ", "category": "trade_sell", "quantity": -1000, "price": 100.0, "amount": 100000.0, "fees": 2.0, "commission": 0.0},
    ]

    m = compute_trading_analysis_metrics(v, preset="1M", today=ref_today)
    self.assertEqual(m["netWorthContext"]["totalNetWorth"], 2000000.0)
    self.assertEqual(m["performance"]["closedTrades"], 5)  # includes carry-in NVDA lot!
    # Realized PnL: +24995 - 20002 - 7502 + 29997 + 9998 = +37486
    self.assertAlmostEqual(m["performance"]["totalRealizedPnl"], 37486.0, places=1)
    self.assertAlmostEqual(m["performance"]["winRatePct"], 60.0, places=1)
    self.assertGreater(m["performance"]["profitFactor"], 1.5)
    # Net-Worth-aware risk: $350k ETHD (2x) + $550k TQQQ (3x) = $900k leveraged (45% of $2M NW)!
    self.assertAlmostEqual(m["riskMetrics"]["currentLeveragedPctOfNetWorth"], 45.0, places=1)
    self.assertGreater(m["riskMetrics"]["impliedGrossLeverage"], 1.4)
    self.assertGreater(m["riskMetrics"]["leveragedEtfPctOfVolume"], 70.0)
    self.assertIn(m["riskMetrics"]["riskLevel"], ("High", "Extreme"))
    self.assertGreaterEqual(m["styleAndBehavior"]["bullBearDirectionFlips"], 1)
    self.assertGreaterEqual(m["styleAndBehavior"]["revengeTradeSignals"], 1)
    self.assertGreater(m["styleAndBehavior"]["sizeUpAfterLossPct"], 0.0)
    self.assertEqual({b["taxBucket"] for b in m["breakdowns"]["byTaxBucket"]}, {"tax_deferred", "taxable"})
    # Verify Cash account trades combine into "taxable" in byTaxBucket & trading_bucket scope
    v_cash_tr = json.loads(json.dumps(v))
    v_cash_tr["transactions"].extend([
        {"id": "tx_c1", "date": "2026-12-19", "accountId": "BOA_CHK", "symbol": "SGOV", "description": "SGOV", "category": "trade_buy", "quantity": 100, "price": 100.0, "amount": -10000.0, "fees": 0.0, "commission": 0.0},
        {"id": "tx_c2", "date": "2026-12-21", "accountId": "BOA_CHK", "symbol": "SGOV", "description": "SGOV", "category": "trade_sell", "quantity": -100, "price": 105.0, "amount": 10500.0, "fees": 0.0, "commission": 0.0},
    ])
    m_cash_tr = compute_trading_analysis_metrics(v_cash_tr, preset="1M", today=ref_today)
    tb_map_cash = {b["taxBucket"]: b["realizedPnl"] for b in m_cash_tr["breakdowns"]["byTaxBucket"]}
    self.assertNotIn("cash", tb_map_cash)
    self.assertAlmostEqual(tb_map_cash["taxable"], 9998.0 + 500.0, places=1)
    m_tb_scoped = compute_trading_analysis_metrics(
        v_cash_tr, preset="1M", today=ref_today,
        scope={"kind": "trading_bucket", "value": "taxable", "label": "Taxable"},
    )
    self.assertAlmostEqual(m_tb_scoped["performance"]["totalRealizedPnl"], 9998.0 + 500.0, places=1)
    self.assertEqual(m_tb_scoped["performance"]["closedTrades"], 2)

    # 3. Privacy anonymization & Chinese prompt generation
    sys_en, usr_en = build_ai_trading_prompt(m, language="en", anonymize_dollars=True)
    self.assertIn("Total Net Worth", sys_en)
    self.assertIn("[REDACTED]", usr_en)
    self.assertNotIn("2000000.0", usr_en)
    self.assertIn("45.0", usr_en)  # % of Net Worth preserved!
    sys_zh, usr_zh = build_ai_trading_prompt(m, language="zh", anonymize_dollars=True)
    self.assertIn("简体中文", sys_zh)
    self.assertIn("强制语言要求", sys_zh)
    self.assertIn("基于总净资产的风险审计", usr_zh)
    self.assertIn("[REDACTED]", usr_zh)
    self.assertNotIn("Verified Trading & Total Net Worth Metrics JSON", usr_zh)
    tr_sys_zh, tr_usr_zh = build_ai_report_translation_prompt("## 1. Executive Verdict\nStrong edge.", target_language="zh")
    self.assertIn("简体中文", tr_sys_zh)
    self.assertIn("Executive Verdict", tr_usr_zh)
    tr_sys_en, tr_usr_en = build_ai_report_translation_prompt("## 1. 核心结论\n稳健。", target_language="en")
    self.assertIn("English", tr_sys_en)
    self.assertIn("核心结论", tr_usr_en)

    # 4. All 6 pluggable AI providers via mocked HTTP / CLI runners
    def _mock_http(url, payload, *, headers=None, timeout=90.0):
      if "generativelanguage.googleapis.com" in url:
        return {"candidates": [{"content": {"parts": [{"text": "## Gemini Review\nSolid edge."}]}}]}
      if "anthropic.com" in url:
        return {"content": [{"type": "text", "text": "## Claude Review\nWatch leverage."}]}
      if "/api/chat" in url:
        return {"message": {"content": "## Ollama Review\nLocal privacy OK."}}
      return {"choices": [{"message": {"content": "## OpenAI Review\nTrim 3x ETF size."}}]}

    r_gem = invoke_ai_provider({"provider": "gemini", "apiKey": "g-key", "model": "gemini-2.5-flash"}, "sys", "usr", http_post=_mock_http)
    self.assertIn("Gemini Review", r_gem["text"])
    r_oai = invoke_ai_provider({"provider": "openai", "apiKey": "o-key", "model": "gpt-4o"}, "sys", "usr", http_post=_mock_http)
    self.assertIn("OpenAI Review", r_oai["text"])
    r_ant = invoke_ai_provider({"provider": "anthropic", "apiKey": "a-key", "model": "claude-3-7-sonnet-latest"}, "sys", "usr", http_post=_mock_http)
    self.assertIn("Claude Review", r_ant["text"])
    r_oll = invoke_ai_provider({"provider": "ollama", "baseUrl": "http://127.0.0.1:11434", "model": "llama3.1:8b"}, "sys", "usr", http_post=_mock_http)
    self.assertIn("Ollama Review", r_oll["text"])
    r_cmp = invoke_ai_provider({"provider": "openai_compatible", "baseUrl": "https://api.deepseek.com/v1", "apiKey": "d-key", "model": "deepseek-chat"}, "sys", "usr", http_post=_mock_http)
    self.assertIn("OpenAI Review", r_cmp["text"])

    cli_seen: dict[str, object] = {}

    def _mock_cli(argv, **kwargs):
      cli_seen["argv"] = argv
      cli_seen["stdin"] = kwargs.get("input", "")
      return subprocess.CompletedProcess(argv, 0, stdout="## Jetski CLI Review\nGreat discipline.", stderr="")

    r_cli = invoke_ai_provider({"provider": "cli", "cliCommand": "jetski --fast"}, "sys-p", "usr-p", cli_runner=_mock_cli)
    self.assertIn("Jetski CLI Review", r_cli["text"])
    self.assertEqual(cli_seen["argv"], ["jetski", "--fast"])
    self.assertIn("usr-p", str(cli_seen["stdin"]))

    # 5. Server HTTP API: config (0600 + secret redaction), metrics, analyze, persistence, delete, backup/restore
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      vpath = tmp / "vault.json"
      vpath.write_text(json.dumps(v), encoding="utf-8")
      ai_cfg_path = tmp / "ai_config.json"

      def _fake_invoker(cfg, sys_p, usr_p):
        if "翻译" in sys_p:
          txt = f"## 1. 核心结论（翻译）\n引擎={cfg['provider']} 模型={cfg['model']}"
        elif "简体中文" in sys_p:
          txt = f"## 1. 核心结论与综合评分\n原生中文报告 引擎={cfg['provider']} 模型={cfg['model']}"
        else:
          txt = f"## Executive Verdict\nProvider={cfg['provider']} Model={cfg['model']}"
        return {
            "text": txt,
            "provider": cfg["provider"],
            "model": cfg.get("model") or cfg.get("cliCommand") or "mock",
        }

      srv = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=vpath, imports_dir=tmp / "imp", archive_dir=tmp / "arch",
          snaptrade_config_path=tmp / "st.json", plaid_config_path=tmp / "pl.json",
          ai_config_path=ai_cfg_path, ai_invoker=_fake_invoker,
      )
      t = threading.Thread(target=srv.serve_forever, daemon=True)
      t.start()
      base = f"http://127.0.0.1:{srv.server_address[1]}"
      try:
        def post_j(ep: str, body: dict) -> dict:
          req = urllib.request.Request(
              f"{base}{ep}",
              data=json.dumps(body).encode("utf-8"),
              headers={"Content-Type": "application/json"},
              method="POST",
          )
          with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

        # Configure Gemini with secret API key -> verify 0600 & redacted from public status
        c_res = post_j("/api/ai/config", {
            "provider": "gemini",
            "model": "gemini-2.5-pro",
            "apiKey": "SUPER-SECRET-AI-KEY-999",
            "anonymizeDollars": True,
        })
        self.assertTrue(c_res["ok"] and c_res["ai"]["configured"] and c_res["ai"]["hasApiKey"])
        self.assertNotIn("SUPER-SECRET-AI-KEY-999", json.dumps(c_res["ai"]))
        self.assertEqual(stat.S_IMODE(os.stat(ai_cfg_path).st_mode), 0o600)

        # Fetch instant verified metrics & prompt
        m_res = post_j("/api/trading/metrics", {"preset": "ALL", "language": "en"})
        self.assertTrue(m_res["ok"])
        self.assertEqual(m_res["metrics"]["performance"]["closedTrades"], 5)
        self.assertIn("[REDACTED]", m_res["fullPrompt"])

        # Run sync analysis -> persisted in vault.json["aiTradingReports"] with translations map
        a_res = post_j("/api/trading/ai-analyze?wait=1", {"preset": "ALL", "language": "en"})
        self.assertTrue(a_res["ok"] and a_res["report"]["provider"] == "gemini")
        self.assertEqual(a_res["report"]["language"], "en")
        self.assertIn("Executive Verdict", a_res["report"]["translations"]["en"])
        self.assertEqual(len(a_res["vault"]["aiTradingReports"]), 1)
        rid = a_res["report"]["id"]

        # Translate saved English report into Simplified Chinese -> cached alongside English!
        t_res = post_j("/api/trading/ai-report/translate?wait=1", {"id": rid, "targetLanguage": "zh"})
        self.assertTrue(t_res["ok"])
        self.assertIn("核心结论（翻译）", t_res["report"]["translations"]["zh"])
        self.assertIn("Executive Verdict", t_res["report"]["translations"]["en"])
        saved_rep = next(r for r in t_res["vault"]["aiTradingReports"] if r["id"] == rid)
        self.assertIn("核心结论（翻译）", saved_rep["translations"]["zh"])

        # Native Chinese generation directly saves language="zh" & translations["zh"]
        zh_res = post_j("/api/trading/ai-analyze?wait=1", {"preset": "ALL", "language": "zh"})
        self.assertTrue(zh_res["ok"] and zh_res["report"]["language"] == "zh")
        self.assertIn("原生中文报告", zh_res["report"]["markdown"])
        self.assertIn("原生中文报告", zh_res["report"]["translations"]["zh"])
        zh_rid = zh_res["report"]["id"]
        self.assertEqual(len(zh_res["vault"]["aiTradingReports"]), 2)

        # Export full backup -> restore into fresh server preserves aiConfig & reports!
        b_res = post_j("/api/backup/export", {})
        bundle = b_res["backup"]
        self.assertEqual(bundle["aiConfig"]["apiKey"], "SUPER-SECRET-AI-KEY-999")

        dst = tmp / "restored"
        dst.mkdir()
        dst_ai = dst / "ai_config.json"
        srv2 = create_server(
            host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
            vault_path=dst / "vault.json", imports_dir=dst / "imp", archive_dir=dst / "arch",
            snaptrade_config_path=dst / "st.json", plaid_config_path=dst / "pl.json",
            ai_config_path=dst_ai, ai_invoker=_fake_invoker,
        )
        t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
        t2.start()
        try:
          req2 = urllib.request.Request(
              f"http://127.0.0.1:{srv2.server_address[1]}/api/backup/restore",
              data=json.dumps(bundle).encode("utf-8"),
              headers={"Content-Type": "application/json"},
              method="POST",
          )
          with urllib.request.urlopen(req2, timeout=5) as r2:
            rst = json.loads(r2.read().decode("utf-8"))
          self.assertTrue(rst["ok"] and rst["restoredAI"] and rst["ai"]["configured"])
          self.assertEqual(len(rst["vault"]["aiTradingReports"]), 2)
          self.assertNotIn("SUPER-SECRET-AI-KEY-999", json.dumps(rst["ai"]))
          self.assertEqual(stat.S_IMODE(os.stat(dst_ai).st_mode), 0o600)
        finally:
          srv2.shutdown()
          srv2.server_close()

        # Delete reports cleanly
        d_res = post_j("/api/trading/ai-report/delete", {"id": rid})
        self.assertTrue(d_res["ok"] and d_res["removed"])
        d_res2 = post_j("/api/trading/ai-report/delete", {"id": zh_rid})
        self.assertTrue(d_res2["ok"] and d_res2["removed"])
        self.assertEqual(len(d_res2["vault"]["aiTradingReports"]), 0)

        # Verify NO default timeout & live elapsedSec + user Stop (aborts real CLI subprocess immediately!)
        from py.ai_client import AIConfigManager, DEFAULT_AI_TIMEOUT_SEC
        self.assertIsNone(DEFAULT_AI_TIMEOUT_SEC)

        cli_mgr = AIConfigManager(config_path=tmp / "ai_cli_stop.json", on_report_saved=srv.vault_store.save_ai_trading_report)
        cli_mgr.configure(provider="cli", cli_command=f"{sys.executable} -c 'import time; time.sleep(30)'")
        t_start = time.monotonic()
        started, st0 = cli_mgr.start_analyze_async(v, preset="1M")
        self.assertTrue(started and st0["analyzing"])
        time.sleep(0.25)
        st_mid = cli_mgr.public_status()
        self.assertTrue(st_mid["analyzing"])
        self.assertGreaterEqual(float(st_mid["elapsedSec"] or 0.0), 0.1)
        stopped, st_stop = cli_mgr.stop_analysis()
        self.assertTrue(stopped and not st_stop["analyzing"] and st_stop["stoppedByUser"])
        if cli_mgr._worker is not None:
          cli_mgr._worker.join(timeout=3.0)
          self.assertFalse(cli_mgr._worker.is_alive())
        self.assertLess(time.monotonic() - t_start, 5.0)
        _, snap_after_stop = srv.vault_store.snapshot()
        self.assertEqual(len(snap_after_stop.get("aiTradingReports") or []), 0)
      finally:
        srv.shutdown()
        srv.server_close()

  def test_fifo_same_day_ordering_carry_in_cd_accrued_interest_401k_gains_and_income_transfers(self) -> None:
    """Verify exact trading P&L & net-worth consistency:
    1) Same-day sell-before-buy hash-ID ordering never drops fills or leaves zombie lots across splits.
    2) Carry-in lots opened before YTD cutoff match accurately on YTD exits.
    3) Brokered CD sales with accrued interest embedded in amount use full cash proceeds.
    4) Fidelity NetBenefits 401(k) REALIZEDGAINLOSS rows are captured in trading realized P&L.
    5) Internal transfers (Interest Credit Transfer, TRANSFERRED FROM/TO VS) & external 401k/Roth
       payroll contributions (TRANSFER: contribution, JOURNAL FRM external trust) classify cleanly."""
    import datetime as dt
    from py.snaptrade_client import repair_snaptrade_vault_anomalies
    from py.state_schema import empty_vault
    from py.trading_analysis import compute_trading_analysis_metrics

    v = empty_vault()
    v["accounts"] = {
        "FID_IRA": {
            "id": "FID_IRA", "name": "JING IRA", "institution": "Fidelity",
            "type": "IRA", "taxBucket": "tax_deferred", "currentValue": 500000.0, "asOf": "2026-12-27",
        },
        "FID_401K": {
            "id": "FID_401K", "name": "LENOVO SAVINGS PLAN", "institution": "Fidelity",
            "type": "401(k)", "taxBucket": "tax_deferred", "currentValue": 500000.0, "asOf": "2026-12-27",
        },
        "SCH_401K": {
            "id": "SCH_401K", "name": "401K", "institution": "Charles Schwab",
            "type": "401(k)", "taxBucket": "tax_deferred", "currentValue": 300000.0, "asOf": "2026-12-27",
        },
        "CITI_SAV": {
            "id": "CITI_SAV", "name": "XXXXXXX7164", "institution": "Citi",
            "type": "Cash & Banking", "taxBucket": "cash", "currentValue": 100000.0, "asOf": "2026-12-27",
        },
        "FID_SAV": {
            "id": "FID_SAV", "name": "JING SAVINGS", "institution": "Fidelity",
            "type": "Cash & Banking", "taxBucket": "cash", "currentValue": 50000.0, "asOf": "2026-12-27",
        },
    }
    v["transactions"] = [
        # A. Carry-in lot bought Dec 31, 2025 ($48.00) and sold Jan 7, 2026 ($50.00) -> +$2,000.00 in YTD
        {"id": "st_01", "date": "2025-12-31", "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "ETHD", "category": "trade_buy", "quantity": 1000.0, "price": 48.0, "amount": -48000.0, "fees": 0.0, "commission": 0.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_02", "date": "2026-01-07", "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "ETHD", "category": "trade_sell", "quantity": -1000.0, "price": 50.0, "amount": 50000.0, "fees": 0.0, "commission": 0.0, "accountTypeFlag": "SnapTrade"},
        # B. Same-day trade where SELL id ('st_0a') sorts BEFORE BUY id ('st_ff')! (+$500.00, ZERO zombie lot!)
        {"id": "st_0a", "date": "2026-06-15", "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "XXRP", "category": "trade_sell", "quantity": -1000.0, "price": 2.50, "amount": 2500.0, "fees": 0.0, "commission": 0.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_ff", "date": "2026-06-15", "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "XXRP", "category": "trade_buy", "quantity": 1000.0, "price": 2.00, "amount": -2000.0, "fees": 0.0, "commission": 0.0, "accountTypeFlag": "SnapTrade"},
        # C. Brokered CD bought @ 1.00 ($100k) and sold @ clean 0.965 ($96.5k) + $1,500 accrued interest -> amt=$98,000 -> P&L = -$2,000 (NOT -$3,500!)
        {"id": "st_cd1", "date": "2026-08-19", "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "46661FJ34", "action": "BUY: JPMORGAN CHASE BK 4.7%31CD FDIC INS", "category": "trade_buy", "quantity": 100000.0, "price": 1.0, "amount": -100000.0, "fees": 0.0, "commission": 0.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_cd2", "date": "2026-12-21", "accountId": "FID_IRA", "accountName": "JING IRA", "symbol": "46661FJ34", "action": "SELL: YOU SOLD JPMORGAN CHASE BK N A CD 4.70000%", "category": "trade_sell", "quantity": -100000.0, "price": 0.965, "amount": 98000.0, "fees": 0.0, "commission": 0.0, "accountTypeFlag": "SnapTrade"},
        # D. Fidelity NetBenefits 401(k) fund exchange + REALIZEDGAINLOSS (+$14,898.45)
        {"id": "st_ex1", "date": "2026-12-17", "accountId": "FID_401K", "accountName": "LENOVO SAVINGS PLAN", "symbol": "PKD5", "action": "EXCHANGEOUT: exchangeOut - SS RSL SMMDCP IDX II", "category": "other", "quantity": -23837.491, "price": 0.0, "amount": -535890.64, "accountTypeFlag": "SnapTrade"},
        {"id": "st_ex2", "date": "2026-12-17", "accountId": "FID_401K", "accountName": "LENOVO SAVINGS PLAN", "symbol": "PKD5", "action": "REALIZEDGAINLOSS: realizedGainLoss - SS RSL SMMDCP IDX II", "category": "other", "quantity": 0.0, "price": 0.0, "amount": 14898.45, "accountTypeFlag": "SnapTrade"},
        # E. Income vs internal transfer rows to verify repair_snaptrade_vault_anomalies
        {"id": "st_ic1", "date": "2026-07-31", "accountId": "CITI_SAV", "accountName": "XXXXXXX7164", "action": "DEPOSIT: Interest Credit Transfer", "category": "contribution", "amount": 800.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_fv1", "date": "2026-09-30", "accountId": "FID_SAV", "accountName": "JING SAVINGS", "action": "WITHDRAWAL: TRANSFERRED TO VS Z33-946607-1 (Cash)", "category": "withdrawal", "amount": -5000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_fv2", "date": "2026-09-30", "accountId": "FID_IRA", "accountName": "JING IRA", "action": "CONTRIBUTION: TRANSFERRED FROM VS Z34-280954-1 (Cash)", "category": "contribution", "amount": 5000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "st_401c", "date": "2026-10-15", "accountId": "FID_401K", "accountName": "LENOVO SAVINGS PLAN", "action": "TRANSFER: contribution - PIMCO STABLE INC II", "category": "transfer_in", "amount": 1345.31, "accountTypeFlag": "SnapTrade"},
        {"id": "st_schc", "date": "2026-10-15", "accountId": "SCH_401K", "accountName": "401K", "action": "TRANSFER: JOURNAL FRM ...745", "category": "transfer_in", "amount": 6000.0, "accountTypeFlag": "SnapTrade"},
        # Internal journal from an account whose suffix (164) IS in the vault must stay transfer_in
        {"id": "st_schi", "date": "2026-10-16", "accountId": "SCH_401K", "accountName": "401K", "action": "TRANSFER: JOURNAL FRM ...164", "category": "transfer_in", "amount": 2000.0, "accountTypeFlag": "SnapTrade"},
    ]

    rep = repair_snaptrade_vault_anomalies(v)
    self.assertEqual(rep["bankingFixed"], 5)
    by_id = {t["id"]: t["category"] for t in v["transactions"]}
    self.assertEqual(by_id["st_ic1"], "transfer_in")
    self.assertEqual(by_id["st_fv1"], "transfer_out")
    self.assertEqual(by_id["st_fv2"], "transfer_in")
    self.assertEqual(by_id["st_401c"], "contribution")
    self.assertEqual(by_id["st_schc"], "contribution")
    self.assertEqual(by_id["st_schi"], "transfer_in")

    m_ytd = compute_trading_analysis_metrics(v, preset="YTD", today=dt.date(2026, 12, 27))
    # Expected YTD Realized P&L: +2000 (carry-in ETHD) + 500 (same-day XXRP) - 2000 (CD w/ accrued int) + 14898.45 (401k RGL) = +15398.45
    self.assertEqual(m_ytd["performance"]["closedTrades"], 4)
    self.assertAlmostEqual(m_ytd["performance"]["totalRealizedPnl"], 15398.45, places=2)

  def test_aggregated_same_day_cross_account_trading_orders_and_account_type_agnostic_ai_analysis(self) -> None:
    """Verify same-day + same-symbol + same-activity aggregation across different account types
    (IRA, Roth IRA, Taxable), VWAP pricing, deduplicated cross-account splits, exact P&L invariance,
    omission of tax-bucket splits, privacy redaction, and HTTP API support."""
    import datetime as dt
    import threading
    import urllib.request
    from py.server import create_server
    from py.state_schema import empty_vault
    from py.trading_analysis import (
        aggregate_trading_orders,
        build_ai_trading_prompt,
        compute_trading_analysis_metrics,
    )

    ref_today = dt.date(2026, 12, 27)
    v = empty_vault()
    v["accounts"] = {
        "FID_IRA": {
            "id": "FID_IRA", "name": "JING IRA", "institution": "Fidelity",
            "type": "IRA", "taxBucket": "tax_deferred", "currentValue": 800000.0,
            "cashValue": 100000.0, "investedValue": 700000.0, "asOf": "2026-12-27",
        },
        "FID_ROTH": {
            "id": "FID_ROTH", "name": "JING ROTH", "institution": "Fidelity",
            "type": "Roth IRA", "taxBucket": "tax_free", "currentValue": 500000.0,
            "cashValue": 50000.0, "investedValue": 450000.0, "asOf": "2026-12-27",
        },
        "FID_TAX": {
            "id": "FID_TAX", "name": "Individual Brokerage", "institution": "Fidelity",
            "type": "Brokerage", "taxBucket": "taxable", "currentValue": 700000.0,
            "cashValue": 50000.0, "investedValue": 650000.0, "asOf": "2026-12-27",
        },
    }
    v["transactions"] = [
        # 3 same-day BUY orders for ETHD across 3 DIFFERENT account types (IRA, Roth, Taxable) -> 4,000 sh @ VWAP $40.50 ($162k, $4 fees)
        {"id": "a1", "date": "2026-12-10", "accountId": "FID_IRA", "symbol": "ETHD", "description": "2x Short Ether", "category": "trade_buy", "quantity": 1000.0, "price": 40.0, "amount": -40000.0, "fees": 1.0, "commission": 0.0},
        {"id": "a2", "date": "2026-12-10", "accountId": "FID_ROTH", "symbol": "ETHD", "description": "2x Short Ether", "category": "trade_buy", "quantity": 1000.0, "price": 41.0, "amount": -41000.0, "fees": 1.0, "commission": 0.0},
        {"id": "a3", "date": "2026-12-10", "accountId": "FID_TAX", "symbol": "ETHD", "description": "2x Short Ether", "category": "trade_buy", "quantity": 2000.0, "price": 40.5, "amount": -81000.0, "fees": 2.0, "commission": 0.0},
        # 3 same-day SELL orders for ETHD across 3 account types -> 4,000 sh @ $50.00 ($200k, $4 fees) -> exact P&L = +$37,992.00
        {"id": "a4", "date": "2026-12-14", "accountId": "FID_IRA", "symbol": "ETHD", "description": "2x Short Ether", "category": "trade_sell", "quantity": -1000.0, "price": 50.0, "amount": 50000.0, "fees": 1.0, "commission": 0.0},
        {"id": "a5", "date": "2026-12-14", "accountId": "FID_ROTH", "symbol": "ETHD", "description": "2x Short Ether", "category": "trade_sell", "quantity": -1000.0, "price": 50.0, "amount": 50000.0, "fees": 1.0, "commission": 0.0},
        {"id": "a6", "date": "2026-12-14", "accountId": "FID_TAX", "symbol": "ETHD", "description": "2x Short Ether", "category": "trade_sell", "quantity": -2000.0, "price": 50.0, "amount": 100000.0, "fees": 2.0, "commission": 0.0},
        # Same-day BUY + SELL on NVDA in same day must remain 2 distinct activities (BUY != SELL)
        {"id": "a7", "date": "2026-12-14", "accountId": "FID_IRA", "symbol": "NVDA", "description": "NVIDIA", "category": "trade_buy", "quantity": 100.0, "price": 140.0, "amount": -14000.0, "fees": 0.0, "commission": 0.0},
        {"id": "a8", "date": "2026-12-14", "accountId": "FID_ROTH", "symbol": "NVDA", "description": "NVIDIA", "category": "trade_buy", "quantity": 100.0, "price": 142.0, "amount": -14200.0, "fees": 0.0, "commission": 0.0},
        {"id": "a9", "date": "2026-12-14", "accountId": "FID_IRA", "symbol": "NVDA", "description": "NVIDIA", "category": "trade_sell", "quantity": -100.0, "price": 145.0, "amount": 14500.0, "fees": 0.0, "commission": 0.0},
        {"id": "a10", "date": "2026-12-14", "accountId": "FID_ROTH", "symbol": "NVDA", "description": "NVIDIA", "category": "trade_sell", "quantity": -100.0, "price": 145.0, "amount": 14500.0, "fees": 0.0, "commission": 0.0},
        # Cross-account 1-for-10 reverse split on XYZ must be applied ONCE (never double-split across 2 accounts!)
        {"id": "s1", "date": "2026-11-01", "accountId": "FID_IRA", "symbol": "XYZ", "description": "XYZ", "category": "trade_buy", "quantity": 1000.0, "price": 5.0, "amount": -5000.0, "fees": 0.0, "commission": 0.0},
        {"id": "s2", "date": "2026-11-01", "accountId": "FID_ROTH", "symbol": "XYZ", "description": "XYZ", "category": "trade_buy", "quantity": 1000.0, "price": 5.0, "amount": -5000.0, "fees": 0.0, "commission": 0.0},
        {"id": "s3", "date": "2026-11-15", "accountId": "FID_IRA", "symbol": "XYZ", "description": "XYZ SPLIT", "category": "corporate_action", "quantity": 100.0, "price": 0.0, "amount": 0.0},
        {"id": "s4", "date": "2026-11-15", "accountId": "FID_IRA", "symbol": "OLDXYZ1", "description": "XYZ SPLIT", "category": "corporate_action", "quantity": -1000.0, "price": 0.0, "amount": 0.0},
        {"id": "s5", "date": "2026-11-15", "accountId": "FID_ROTH", "symbol": "XYZ", "description": "XYZ SPLIT", "category": "corporate_action", "quantity": 100.0, "price": 0.0, "amount": 0.0},
        {"id": "s6", "date": "2026-11-15", "accountId": "FID_ROTH", "symbol": "OLDXYZ2", "description": "XYZ SPLIT", "category": "corporate_action", "quantity": -1000.0, "price": 0.0, "amount": 0.0},
        {"id": "s7", "date": "2026-12-20", "accountId": "FID_IRA", "symbol": "XYZ", "description": "XYZ", "category": "trade_sell", "quantity": -100.0, "price": 60.0, "amount": 6000.0, "fees": 0.0, "commission": 0.0},
        {"id": "s8", "date": "2026-12-20", "accountId": "FID_ROTH", "symbol": "XYZ", "description": "XYZ", "category": "trade_sell", "quantity": -100.0, "price": 60.0, "amount": 6000.0, "fees": 0.0, "commission": 0.0},
    ]

    # 1. Per-account raw vs Aggregated mode comparison
    m_raw = compute_trading_analysis_metrics(v, preset="1M", today=ref_today, aggregate_trades=False)
    m_agg = compute_trading_analysis_metrics(v, preset="1M", today=ref_today, aggregate_trades=True)

    # Exact total realized P&L invariance: ETHD (+37,992) + NVDA (+800) + XYZ (+2,000) = +40,792.00
    self.assertAlmostEqual(m_raw["performance"]["totalRealizedPnl"], 40792.0, places=2)
    self.assertAlmostEqual(m_agg["performance"]["totalRealizedPnl"], 40792.0, places=2)

    # Trade count consolidation: Raw=7 closed round-trips (12 fills), Aggregated=3 closed trades (5 aggregated orders)
    self.assertEqual(m_raw["performance"]["closedTrades"], 7)
    self.assertEqual(m_agg["performance"]["closedTrades"], 3)
    self.assertEqual(m_agg["aggregation"]["rawOrderCount"], 12)
    self.assertEqual(m_agg["aggregation"]["aggregatedTradeCount"], 5)
    self.assertTrue(m_agg["aggregation"]["enabled"] and m_agg["aggregation"]["ignoreAccountTypes"])

    # Verify aggregated order details (VWAP, merged count, notional, % NW)
    by_key = {(o["date"], o["symbol"], o["activityType"]): o for o in m_agg["aggregation"]["aggregatedOrders"]}
    ethd_buy = by_key[("2026-12-10", "ETHD", "BUY")]
    self.assertEqual(ethd_buy["rawOrderCount"], 3)
    self.assertAlmostEqual(ethd_buy["quantity"], 4000.0, places=4)
    self.assertAlmostEqual(ethd_buy["avgPrice"], 40.5, places=4)
    self.assertAlmostEqual(ethd_buy["notional"], 162000.0, places=2)
    self.assertAlmostEqual(ethd_buy["pctOfNetWorth"], 8.1, places=2)
    self.assertAlmostEqual(ethd_buy["fees"], 4.0, places=2)

    ethd_sell = by_key[("2026-12-14", "ETHD", "SELL")]
    self.assertEqual(ethd_sell["rawOrderCount"], 3)
    self.assertAlmostEqual(ethd_sell["notional"], 200000.0, places=2)
    self.assertAlmostEqual(m_agg["riskMetrics"]["maxSingleTradeDollar"], 200000.0, places=2)
    self.assertAlmostEqual(m_agg["riskMetrics"]["maxSingleTradePctOfNetWorth"], 10.0, places=2)
    # Raw mode only saw max $100k (5.0% NW) because trades were split across IRA/Roth/Taxable!
    self.assertAlmostEqual(m_raw["riskMetrics"]["maxSingleTradeDollar"], 100000.0, places=2)

    # NVDA same-day BUY & SELL stayed distinct (2 aggregated orders, each merged from 2 accounts)
    self.assertEqual(by_key[("2026-12-14", "NVDA", "BUY")]["rawOrderCount"], 2)
    self.assertEqual(by_key[("2026-12-14", "NVDA", "SELL")]["rawOrderCount"], 2)

    # Account types completely ignored: byTaxBucket empty AND bucket scope ignored in aggregated mode!
    self.assertEqual(len(m_raw["breakdowns"]["byTaxBucket"]), 3)
    self.assertEqual(m_agg["breakdowns"]["byTaxBucket"], [])
    m_agg_bkt = compute_trading_analysis_metrics(
        v, preset="1M", today=ref_today, scope={"kind": "bucket", "value": "taxable"}, aggregate_trades=True
    )
    self.assertEqual(m_agg_bkt["performance"]["closedTrades"], 3)
    self.assertAlmostEqual(m_agg_bkt["performance"]["totalRealizedPnl"], 40792.0, places=2)

    # 2. Prompts (EN & ZH) instruct account-type-agnostic analysis, include aggregatedOrders, & redact dollars in privacy mode
    sys_en, usr_en = build_ai_trading_prompt(m_agg, language="en", anonymize_dollars=True)
    self.assertIn("AGGREGATED ACCOUNT-TYPE-AGNOSTIC MODE", sys_en)
    self.assertIn("aggregatedOrdersColumns", usr_en)
    self.assertIn("aggregatedOrders", usr_en)
    self.assertNotIn("byTaxBucket", usr_en)
    self.assertIn("[REDACTED]", usr_en)
    self.assertNotIn("162000.0", usr_en)
    self.assertNotIn("vwapPrice", usr_en)  # omitted in privacy mode!
    self.assertIn("8.1", usr_en)  # % of NW preserved!

    sys_zh, usr_zh = build_ai_trading_prompt(m_agg, language="zh", anonymize_dollars=False)
    self.assertIn("不区分账户类型", sys_zh)
    self.assertIn("aggregatedOrders", usr_zh)
    self.assertNotIn("byTaxBucket", usr_zh)

    # 3. Direct helper test & HTTP server endpoint support
    direct = aggregate_trading_orders([
        {"date": "2026-12-10", "symbol": "AAPL", "activityType": "BUY", "quantity": 10, "notional": 2000, "fees": 0, "accountId": "A"},
        {"date": "2026-12-10", "symbol": "AAPL", "activityType": "BUY", "quantity": 30, "notional": 6600, "fees": 2, "accountId": "B"},
    ], risk_nw_base=100000.0)
    self.assertEqual(len(direct), 1)
    self.assertAlmostEqual(direct[0]["avgPrice"], 215.0, places=4)
    self.assertAlmostEqual(direct[0]["pctOfNetWorth"], 8.6, places=2)

    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      vpath = tmp / "vault.json"
      vpath.write_text(json.dumps(v), encoding="utf-8")
      seen_prompts: list[str] = []

      def _inv(cfg, sp, up):
        seen_prompts.append(sp)
        return {"text": "## 1. Consolidated Review\nAggregated OK.", "provider": cfg["provider"], "model": "mock"}

      srv = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=vpath, imports_dir=tmp / "imp", archive_dir=tmp / "arch",
          snaptrade_config_path=tmp / "st.json", plaid_config_path=tmp / "pl.json",
          ai_config_path=tmp / "ai.json", ai_invoker=_inv,
      )
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base = f"http://127.0.0.1:{srv.server_address[1]}"
      try:
        def post_j(ep: str, body: dict) -> dict:
          req = urllib.request.Request(
              f"{base}{ep}",
              data=json.dumps(body).encode("utf-8"),
              headers={"Content-Type": "application/json"},
              method="POST",
          )
          with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

        post_j("/api/ai/config", {"provider": "gemini", "apiKey": "k-agg"})
        rm = post_j("/api/trading/metrics", {"preset": "ALL", "aggregateTrades": True})
        self.assertTrue(rm["ok"] and rm["metrics"]["aggregation"]["enabled"])
        self.assertEqual(rm["metrics"]["performance"]["closedTrades"], 3)
        ra = post_j("/api/trading/ai-analyze?wait=1", {"preset": "ALL", "aggregateTrades": True, "language": "en"})
        self.assertTrue(ra["ok"] and ra["report"]["aggregatedTrades"] and ra["report"]["ignoreAccountTypes"])
        self.assertTrue(any("AGGREGATED ACCOUNT-TYPE-AGNOSTIC MODE" in p for p in seen_prompts))
      finally:
        srv.shutdown()
        srv.server_close()

  def test_spending_category_overrides_and_similar_rules_persistence(self) -> None:
    """Verify spendingCategoryOverrides & spendingCategoryRules sanitize cleanly, persist via
    POST /api/vault (settingsOnly), survive reload & CSV merge, and round-trip via backup/restore."""
    import threading
    import urllib.request
    from py.server import VaultStore, create_server
    from py.state_schema import empty_vault, sanitize_spending_category_settings

    # 1. Direct sanitizer validation (dedupes case/whitespace, rejects <2-char patterns)
    s = {
        "spendingCategoryOverrides": {"tx-1": "  Groceries  ", "": "Dining", "tx-2": ""},
        "spendingCategoryRules": [
            {"pattern": "  COSTCO   WHSE ", "category": "Shopping & Retail", "updatedAt": "2026-12-01T00:00:00Z"},
            {"pattern": "costco whse", "category": "Groceries", "updatedAt": "2026-12-27T00:00:00Z"},
            {"pattern": "x", "category": "Dining & Restaurants"},
            {"pattern": "blue bottle", "category": "Dining & Restaurants", "updatedAt": "2026-12-27T01:00:00Z"},
        ],
    }
    sanitize_spending_category_settings(s)
    self.assertEqual(s["spendingCategoryOverrides"], {"tx-1": "Groceries"})
    self.assertEqual(len(s["spendingCategoryRules"]), 2)
    by_pat = {r["pattern"]: r["category"] for r in s["spendingCategoryRules"]}
    self.assertEqual(by_pat["costco whse"], "Groceries")
    self.assertEqual(by_pat["blue bottle"], "Dining & Restaurants")

    # 2. HTTP persistence + VaultStore reload + backup/restore round-trip
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      vpath = tmp / "vault.json"
      vpath.write_text(json.dumps(empty_vault()), encoding="utf-8")
      srv = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=vpath, imports_dir=tmp / "imp", archive_dir=tmp / "arch",
          snaptrade_config_path=tmp / "st.json", plaid_config_path=tmp / "pl.json",
          ai_config_path=tmp / "ai.json",
      )
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base = f"http://127.0.0.1:{srv.server_address[1]}"
      try:
        def post_j(ep: str, body: dict) -> dict:
          req = urllib.request.Request(
              f"{base}{ep}",
              data=json.dumps(body).encode("utf-8"),
              headers={"Content-Type": "application/json"},
              method="POST",
          )
          with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

        res = post_j("/api/vault", {
            "settingsOnly": True,
            "settings": {
                "spendingCategoryOverrides": {"tx-99": "Education & Family"},
                "spendingCategoryRules": [
                    {"pattern": "COSTCO WHSE", "category": "Groceries", "updatedAt": "2026-12-27T10:00:00Z"},
                    {"pattern": "a", "category": "Ignored Too Short"},
                ],
            },
        })
        self.assertTrue(res["ok"])

        # Export full backup, reset vault, then restore -> rules & overrides must come back intact
        exp = post_j("/api/backup/export", {})
        self.assertTrue(exp["ok"])
        exp_settings = exp["backup"]["vault"]["settings"]
        self.assertEqual(exp_settings["spendingCategoryOverrides"], {"tx-99": "Education & Family"})
        self.assertEqual(len(exp_settings["spendingCategoryRules"]), 1)
        self.assertEqual(exp_settings["spendingCategoryRules"][0]["pattern"], "costco whse")

        post_j("/api/reset", {})
        rst = post_j("/api/backup/restore", exp["backup"])
        self.assertTrue(rst["ok"] and rst["restoredVault"])
      finally:
        srv.shutdown()
        srv.server_close()

      # Fresh VaultStore reload from disk verifies durable storage
      reloaded = VaultStore(vpath).snapshot()[1]
      self.assertEqual(reloaded["settings"]["spendingCategoryOverrides"], {"tx-99": "Education & Family"})
      self.assertEqual(reloaded["settings"]["spendingCategoryRules"][0]["category"], "Groceries")

  def test_holding_asset_class_overrides_persistence_trading_metrics_and_backup(self) -> None:
    """Verify holdingClassOverrides sanitize cleanly, respect account > symbol > default precedence,
    propagate into trading_analysis exposure metrics, and persist across vault save & backup/restore."""
    import threading
    import urllib.request
    from py.server import VaultStore, create_server
    from py.state_schema import (
        empty_vault,
        resolve_holding_asset_class,
        sanitize_spending_category_settings,
    )
    from py.trading_analysis import compute_trading_analysis_metrics

    # 1. Sanitizer & precedence
    settings = {
        "holdingClassOverrides": {
            " sgov ": " Cash & Core ",
            "FID_IRA|sgov": "Fixed Income",
            "bad|": "Ignored",
            "": "Ignored",
            "XYZ": "",
        }
    }
    sanitize_spending_category_settings(settings)
    self.assertEqual(settings["holdingClassOverrides"], {
        "SGOV": "Cash & Core",
        "FID_IRA|SGOV": "Fixed Income",
    })
    self.assertEqual(resolve_holding_asset_class("SGOV", "US Equities", settings, "FID_TAX"), "Cash & Core")
    self.assertEqual(resolve_holding_asset_class("SGOV", "US Equities", settings, "FID_IRA"), "Fixed Income")
    self.assertEqual(resolve_holding_asset_class("VOO", "US Index & ETFs", settings, "FID_TAX"), "US Index & ETFs")

    # 2. Trading analysis risk exposure honors holdingClassOverrides
    v = empty_vault()
    v["accounts"] = {
        "FID_TAX": {
            "id": "FID_TAX", "name": "Individual", "institution": "Fidelity",
            "type": "Brokerage", "taxBucket": "taxable", "currentValue": 100000.0,
            "cashValue": 0.0, "investedValue": 100000.0, "asOf": "2026-12-28",
        }
    }
    v["positions"] = [
        {"accountId": "FID_TAX", "symbol": "CUSTC", "description": "Custom Crypto Trust", "quantity": 100, "lastPrice": 250.0, "currentValue": 25000.0, "assetClass": "US Equities", "isCoreCash": False},
        {"accountId": "FID_TAX", "symbol": "SGOV", "description": "iShares 0-3 Month Treasury", "quantity": 750, "lastPrice": 100.0, "currentValue": 75000.0, "assetClass": "US Equities", "isCoreCash": False},
    ]
    v["settings"]["holdingClassOverrides"] = {"CUSTC": "Crypto & Digital", "SGOV": "Cash & Core"}
    m = compute_trading_analysis_metrics(v, preset="ALL")
    self.assertAlmostEqual(m["riskMetrics"]["currentCryptoPctOfNetWorth"], 25.0, places=1)
    # SGOV overridden to Cash & Core should not inflate top-1 risky equity concentration
    self.assertAlmostEqual(m["riskMetrics"]["top1HoldingPctOfNetWorth"], 25.0, places=1)

    # 3. HTTP settingsOnly persistence + backup export/restore + VaultStore reload
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      vpath = tmp / "vault.json"
      vpath.write_text(json.dumps(empty_vault()), encoding="utf-8")
      srv = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=vpath, imports_dir=tmp / "imp", archive_dir=tmp / "arch",
          snaptrade_config_path=tmp / "st.json", plaid_config_path=tmp / "pl.json",
          ai_config_path=tmp / "ai.json",
      )
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base = f"http://127.0.0.1:{srv.server_address[1]}"
      try:
        def post_j(ep: str, body: dict) -> dict:
          req = urllib.request.Request(
              f"{base}{ep}",
              data=json.dumps(body).encode("utf-8"),
              headers={"Content-Type": "application/json"},
              method="POST",
          )
          with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

        res = post_j("/api/vault", {
            "settingsOnly": True,
            "settings": {
                "holdingClassOverrides": {
                    "sgov": "Cash & Core",
                    "FID_IRA|sgov": "Fixed Income",
                    "MYETF": "Leveraged ETFs",
                }
            },
        })
        self.assertTrue(res["ok"])

        exp = post_j("/api/backup/export", {})
        self.assertTrue(exp["ok"])
        self.assertEqual(exp["backup"]["vault"]["settings"]["holdingClassOverrides"], {
            "SGOV": "Cash & Core",
            "FID_IRA|SGOV": "Fixed Income",
            "MYETF": "Leveraged ETFs",
        })
        post_j("/api/reset", {})
        rst = post_j("/api/backup/restore", exp["backup"])
        self.assertTrue(rst["ok"] and rst["restoredVault"])
      finally:
        srv.shutdown()
        srv.server_close()

      reloaded = VaultStore(vpath).snapshot()[1]
      self.assertEqual(reloaded["settings"]["holdingClassOverrides"]["SGOV"], "Cash & Core")
      self.assertEqual(reloaded["settings"]["holdingClassOverrides"]["FID_IRA|SGOV"], "Fixed Income")
      self.assertEqual(reloaded["settings"]["holdingClassOverrides"]["MYETF"], "Leveraged ETFs")

  def test_positions_csv_day_gain_matches_net_worth_change_after_intraday_trades(self) -> None:
    """Fidelity Positions CSV Today's Gain/Loss column only sums currently open lots and omits
    realized intraday P&L from closed/rotated positions. Account dayGain must use prior-day
    balanceHistory whenever available so Today's Change matches Total Net Worth change exactly,
    while keeping broker CSV dayGain on brand-new accounts/vaults with no prior history."""
    import datetime as dt
    from py.fidelity_parser import merge_parsed_into_vault, parse_positions_csv
    from py.snaptrade_client import repair_snaptrade_vault_anomalies
    from py.state_schema import empty_vault

    today_d = dt.date(2026, 12, 28)
    yest_d = dt.date(2026, 12, 27)
    today_s = today_d.isoformat()
    yest_s = yest_d.isoformat()

    # 1. Existing vault with yesterday's close balances (JING IRA=$1,180,000, JING HSA=$395,000)
    vault = empty_vault()
    vault["accounts"] = {
        "1140838769": {
            "id": "1140838769", "number": "234561659", "name": "JING IRA", "institution": "Fidelity",
            "type": "Traditional IRA", "taxBucket": "tax_deferred", "snapTradeId": "st-ira",
            "currentValue": 1180000.0, "cashValue": 0.0, "investedValue": 1180000.0,
            "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": yest_s,
        },
        "680852027": {
            "id": "680852027", "number": "234562458", "name": "JING HSA", "institution": "Fidelity",
            "type": "HSA", "taxBucket": "tax_free", "snapTradeId": "st-hsa",
            "currentValue": 395000.0, "cashValue": 0.0, "investedValue": 395000.0,
            "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": yest_s,
        },
    }
    vault["balanceHistory"] = [
        {"date": yest_s, "accountId": "1140838769", "balance": 1180000.0, "source": "snaptrade_api"},
        {"date": yest_s, "accountId": "680852027", "balance": 395000.0, "source": "snaptrade_api"},
    ]

    # User traded intraday: JING IRA grew +$41,500 ($1,221,500) though open-lot CSV gain is only +$30,900;
    # JING HSA grew +$25,000 ($420,000) though open-lot CSV gain is only +$6,200;
    # Brand-new Youth account (no prior history) appears with $100 and +$2 broker gain.
    csv_txt = f"""Account Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar,Today's Gain/Loss Percent,Total Gain/Loss Dollar,Total Gain/Loss Percent,Percent Of Account,Cost Basis Total,Average Cost Basis,Type
234561659,JING IRA,SOXX,ISHARES SEMICONDUCTOR,7900,$141.50,+$3.50,"$1,117,850.00",+$29900.00,+2.75%,"$50,000.00",+4.68%,91.51%,"$1,067,850.00",$135.17,Cash
234561659,JING IRA,ETHT,PROSHARES ULTRA ETHER,18250,$5.68,+$0.05,"$103,650.00",+$1000.00,+0.97%,"$1,000.00",+0.97%,8.49%,"$102,650.00",$5.62,Cash
234562458,JING HSA,YINN,DIREXION CHINA 3X,21385,$19.64,+$0.29,"$420,000.00",+$6200.00,+1.50%,"$6,200.00",+1.50%,100.00%,"$413,800.00",$19.35,Cash
Z99999999,Youth Account,VOO,VANGUARD S&P 500,0.2,$500.00,+$10.00,"$100.00",+$2.00,+2.04%,"$2.00",+2.04%,100.00%,"$98.00",$490.00,Cash

"Date downloaded {today_s}"
"""
    parsed = parse_positions_csv(csv_txt, f"Portfolio_Positions_Dec-28-2026.csv")
    merge_parsed_into_vault(vault, parsed)

    # Accounts with prior-day balanceHistory MUST match exact Net Worth delta (including realized intraday profit!)
    ira = vault["accounts"]["1140838769"]
    hsa = vault["accounts"]["680852027"]
    youth = vault["accounts"]["Z99999999"]
    self.assertAlmostEqual(ira["dayGain"], 41500.0, places=2)
    self.assertEqual(ira["dayGainSource"], "balance_history")
    self.assertEqual(ira["dayPrevDate"], yest_s)
    self.assertAlmostEqual(hsa["dayGain"], 25000.0, places=2)
    self.assertEqual(hsa["dayGainSource"], "balance_history")
    # Brand-new account with zero prior history keeps CSV broker dayGain cleanly
    self.assertAlmostEqual(youth["dayGain"], 2.0, places=2)
    self.assertEqual(youth["dayGainSource"], "broker")

    # Individual open positions keep their exact Fidelity CSV broker dayGain
    ira_pos_sum = sum(p["dayGain"] for p in vault["positions"] if p["accountId"] == "1140838769")
    self.assertAlmostEqual(ira_pos_sum, 30900.0, places=2)

    # 2. repair_snaptrade_vault_anomalies self-heals legacy already-imported positions_csv vaults idempotently
    ira["dayGain"] = 30900.0
    ira["dayGainSource"] = "broker"
    hsa["dayGain"] = 6200.0
    hsa["dayGainSource"] = "broker"
    rep1 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep1["dayGainsFixed"], 2)
    self.assertAlmostEqual(ira["dayGain"], 41500.0, places=2)
    self.assertAlmostEqual(hsa["dayGain"], 25000.0, places=2)
    self.assertEqual(ira["dayGainSource"], "balance_history")
    # Second pass is strictly idempotent
    rep2 = repair_snaptrade_vault_anomalies(vault)
    self.assertEqual(rep2["dayGainsFixed"], 0)

    # 3. All-cash Fidelity account (e.g. JING SAVINGS receiving +$37,700 pending transfer) MUST
    #    remain protected against stale delayed SnapTrade sync even when brokerSyncedAt is newer,
    #    and live market quotes MUST mark preserved CSV holdings in 1:1 lockstep with Net Worth & Today's Change!
    from py.server import VaultStore
    import tempfile
    with tempfile.TemporaryDirectory() as td_sync:
      vpath = Path(td_sync) / "vault.json"
      v0 = empty_vault()
      v0["accounts"] = {
          "1140838769": {
              "id": "1140838769", "number": "234561659", "name": "JING IRA", "institution": "Fidelity",
              "institutionFreshness": "delayed", "positionsSource": "snaptrade_api",
              "type": "Traditional IRA", "taxBucket": "tax_deferred", "snapTradeId": "st-ira",
              "currentValue": 1180000.0, "cashValue": 0.0, "investedValue": 1180000.0,
              "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": yest_s, "positionsSig": "old_sig_1",
          },
          "1014436776": {
              "id": "1014436776", "number": "234569999", "name": "JING SAVINGS", "institution": "Fidelity",
              "institutionFreshness": "delayed", "positionsSource": "snaptrade_api",
              "type": "Cash Management", "taxBucket": "cash", "snapTradeId": "st-sav",
              "currentValue": 140000.0, "cashValue": 140000.0, "investedValue": 0.0,
              "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": yest_s, "positionsSig": "ALL_CASH",
          },
      }
      v0["balanceHistory"] = [
          {"date": yest_s, "accountId": "1140838769", "balance": 1180000.0, "source": "snaptrade_api"},
          {"date": yest_s, "accountId": "1014436776", "balance": 140000.0, "source": "snaptrade_api"},
      ]
      vpath.write_text(json.dumps(v0), encoding="utf-8")
      store = VaultStore(vpath)

      csv_with_xfer = f"""Account Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar,Today's Gain/Loss Percent,Total Gain/Loss Dollar,Total Gain/Loss Percent,Percent Of Account,Cost Basis Total,Average Cost Basis,Type
234561659,JING IRA,SOXX,ISHARES SEMICONDUCTOR,8000,$141.50,+$3.50,"$1,132,000.00",+$29000.00,+2.63%,"$50,000.00",+4.62%,92.67%,"$1,082,000.00",$135.25,Cash
234561659,JING IRA,SPAXX**,FIDELITY GOVT MONEY MARKET,,,--,"$89,500.00",--,--,--,--,7.33%,--,--,Cash
234569999,JING SAVINGS,SPAXX**,FIDELITY GOVT MONEY MARKET,,,--,"$140,000.00",--,--,--,--,78.78%,--,--,Cash
234569999,JING SAVINGS,Pending Activity,Pending Activity,,,--,"$37,700.00",--,--,--,--,21.22%,--,--,Cash

"Date downloaded {today_s}"
"""
      store.ingest_parsed(parse_positions_csv(csv_with_xfer, "Portfolio_Positions_Dec-28-2026.csv"))
      _, snap1 = store.snapshot()
      self.assertAlmostEqual(snap1["accounts"]["1014436776"]["currentValue"], 177700.0, places=2)
      self.assertTrue(snap1["accounts"]["1014436776"]["csvOverrideChangedHoldings"])
      self.assertAlmostEqual(snap1["accounts"]["1140838769"]["dayGain"], 41500.0, places=2)

      # Subsequent delayed SnapTrade sync returns stale Fidelity ($140,000 JING SAVINGS, old_sig_1 IRA)
      # with a NEWER brokerSyncedAt, PLUS live Schwab quote for SOXX = $143.50 (+$2.00/sh -> +$16,000!)
      stale_snap_parsed = {
          "kind": "snaptrade_api",
          "asOf": today_s,
          "accounts": {
              "1140838769": {
                  "id": "1140838769", "name": "JING IRA", "institution": "Fidelity",
                  "institutionFreshness": "delayed", "brokerSyncedAt": "2099-12-28T21:00:00Z",
                  "positionsSource": "snaptrade_api", "positionsSig": "old_sig_1",
                  "type": "Traditional IRA", "taxBucket": "tax_deferred", "snapTradeId": "st-ira",
                  "currentValue": 1180000.0, "cashValue": 0.0, "investedValue": 1180000.0, "asOf": today_s,
              },
              "1014436776": {
                  "id": "1014436776", "name": "JING SAVINGS", "institution": "Fidelity",
                  "institutionFreshness": "delayed", "brokerSyncedAt": "2099-12-28T21:00:00Z",
                  "positionsSource": "snaptrade_api", "positionsSig": "ALL_CASH",
                  "type": "Cash Management", "taxBucket": "cash", "snapTradeId": "st-sav",
                  "currentValue": 140000.0, "cashValue": 140000.0, "investedValue": 0.0, "asOf": today_s,
              },
          },
          "positions": [
              {"accountId": "SCHWAB1", "symbol": "SOXX", "quantity": 100.0, "lastPrice": 143.50, "marketQuotePrice": 143.50, "prevClose": 141.76, "quoteTradeDate": today_s, "currentValue": 14350.0, "dayGainSource": "market_quote", "isCoreCash": False, "asOf": today_s},
          ],
          "balanceHistory": [
              {"date": today_s, "accountId": "1140838769", "balance": 1180000.0, "source": "snaptrade_api"},
              {"date": today_s, "accountId": "1014436776", "balance": 140000.0, "source": "snaptrade_api"},
          ],
          "transactions": [],
          "orders": [],
      }
      sum_sync, _ = store.ingest_parsed(stale_snap_parsed)
      self.assertIn("1014436776", sum_sync["preservedCsvAccounts"])
      self.assertIn("1140838769", sum_sync["preservedCsvAccounts"])
      _, snap2 = store.snapshot()
      # 1. JING SAVINGS kept its $37,700 pending transfer intact!
      self.assertAlmostEqual(snap2["accounts"]["1014436776"]["currentValue"], 177700.0, places=2)
      # 2. JING IRA SOXX marked live from $141.50 -> $143.50 (+$16,000) across position, account, balanceHistory & dayGain!
      soxx_p = next(p for p in snap2["positions"] if p["accountId"] == "1140838769" and p["symbol"] == "SOXX")
      self.assertAlmostEqual(soxx_p["lastPrice"], 143.50, places=2)
      self.assertAlmostEqual(soxx_p["currentValue"], 1148000.0, places=2)
      self.assertAlmostEqual(soxx_p["dayGain"], 45000.0, places=2)  # $29,000 CSV + 8000*($143.50-$141.50)
      self.assertAlmostEqual(snap2["accounts"]["1140838769"]["currentValue"], 1237500.0, places=2)
      self.assertAlmostEqual(snap2["accounts"]["1140838769"]["dayGain"], 57500.0, places=2)  # $1,237,500 - $1,180,000!
      ira_bh_today = [pt for pt in snap2["balanceHistory"] if pt["accountId"] == "1140838769" and pt["date"] == today_s]
      self.assertAlmostEqual(ira_bh_today[0]["balance"], 1237500.0, places=2)

      # 3. Repeated live quote refresh at pullback price $143.00 computes exact CSV-anchored delta with zero drift!
      store.enrich_market_quotes(
          lambda _s: {"SOXX": {"symbol": "SOXX", "price": 143.00, "prevClose": 141.76, "tradeDate": today_s}},
          force=True,
      )
      _, snap3 = store.snapshot()
      soxx_p3 = next(p for p in snap3["positions"] if p["accountId"] == "1140838769" and p["symbol"] == "SOXX")
      self.assertAlmostEqual(soxx_p3["dayGain"], 41000.0, places=2)  # $29,000 + 8000*($143.00-$141.50)
      self.assertAlmostEqual(snap3["accounts"]["1140838769"]["currentValue"], 1233500.0, places=2)
      self.assertAlmostEqual(snap3["accounts"]["1140838769"]["dayGain"], 53500.0, places=2)

      # 4. Once Fidelity Akoya actually settles $177,700 overnight, SnapTrade cleanly resumes JING SAVINGS!
      settled_snap = dict(stale_snap_parsed)
      settled_snap["accounts"] = {
          "1014436776": dict(stale_snap_parsed["accounts"]["1014436776"], currentValue=177700.0, cashValue=177700.0),
      }
      settled_snap["positions"] = []
      settled_snap["balanceHistory"] = [
          {"date": today_s, "accountId": "1014436776", "balance": 177700.0, "source": "snaptrade_api"},
      ]
      sum_settled, _ = store.ingest_parsed(settled_snap)
      self.assertNotIn("1014436776", sum_settled["preservedCsvAccounts"])
      _, snap4 = store.snapshot()
      self.assertEqual(snap4["accounts"]["1014436776"]["positionsSource"], "snaptrade_api")
      self.assertAlmostEqual(snap4["accounts"]["1014436776"]["currentValue"], 177700.0, places=2)

  def test_extended_hours_quote_auto_sync_scheduler_and_endpoints(self) -> None:
    import datetime as dt
    import time
    from zoneinfo import ZoneInfo
    from py.market_quotes import (
        is_us_extended_hours_window,
        is_us_regular_market_open,
        next_us_extended_hours_ts,
    )
    from py.server import ExtQuoteAutoSyncManager, VaultStore, create_server

    et = ZoneInfo("America/New_York")

    # 1. Verify US regular-hours / extended-hours / weekend / holiday session windows
    ts_mon_reg = dt.datetime(2026, 12, 28, 11, 0, tzinfo=et).timestamp()
    ts_mon_ah = dt.datetime(2026, 12, 28, 17, 0, tzinfo=et).timestamp()
    ts_tue_pm = dt.datetime(2026, 12, 29, 6, 0, tzinfo=et).timestamp()
    ts_sat_dead = dt.datetime(2026, 12, 26, 14, 0, tzinfo=et).timestamp()
    ts_sun_open = dt.datetime(2026, 12, 27, 20, 0, tzinfo=et).timestamp()
    ts_xmas_noon = dt.datetime(2026, 12, 25, 12, 0, tzinfo=et).timestamp()
    ts_xmas_eve = dt.datetime(2026, 12, 25, 19, 0, tzinfo=et).timestamp()

    self.assertTrue(is_us_regular_market_open(ts_mon_reg))
    self.assertFalse(is_us_extended_hours_window(ts_mon_reg))
    nxt_from_reg = dt.datetime.fromtimestamp(next_us_extended_hours_ts(ts_mon_reg), et)
    self.assertEqual((nxt_from_reg.date().isoformat(), nxt_from_reg.hour, nxt_from_reg.minute), ("2026-12-28", 16, 0))

    self.assertFalse(is_us_regular_market_open(ts_mon_ah))
    self.assertTrue(is_us_extended_hours_window(ts_mon_ah))
    self.assertTrue(is_us_extended_hours_window(ts_tue_pm))
    self.assertFalse(is_us_regular_market_open(ts_sat_dead))
    self.assertFalse(is_us_extended_hours_window(ts_sat_dead))
    nxt_from_sat = dt.datetime.fromtimestamp(next_us_extended_hours_ts(ts_sat_dead), et)
    self.assertEqual((nxt_from_sat.date().isoformat(), nxt_from_sat.hour, nxt_from_sat.minute), ("2026-12-27", 19, 55))
    self.assertTrue(is_us_extended_hours_window(ts_sun_open))
    self.assertFalse(is_us_regular_market_open(ts_xmas_noon))
    self.assertFalse(is_us_extended_hours_window(ts_xmas_noon))
    self.assertTrue(is_us_extended_hours_window(ts_xmas_eve))

    # 2. Verify ExtQuoteAutoSyncManager periodic ticks, error recovery, and regular-hours cleanup
    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      vpath = tmp / "vault.json"
      v0 = empty_vault()
      v0["accounts"] = {
          "ACCT1": {
              "id": "ACCT1", "name": "Brokerage", "institution": "Fidelity",
              "type": "Brokerage", "taxBucket": "taxable", "currentValue": 14000.0,
              "cashValue": 0.0, "investedValue": 14000.0, "asOf": "2026-12-28",
          }
      }
      v0["positions"] = [{
          "accountId": "ACCT1", "accountName": "Brokerage", "symbol": "NVDA",
          "description": "NVIDIA", "quantity": 100.0, "lastPrice": 140.0,
          "currentValue": 14000.0, "costBasis": 10000.0, "dayGain": 500.0,
          "dayGainPct": 5.0, "dayGainSource": "broker", "isCoreCash": False,
          "asOf": "2026-12-28",
      }]
      vpath.write_text(json.dumps(v0), encoding="utf-8")
      store = VaultStore(vpath)

      fake_now = [ts_mon_ah]
      state = {
          "calls": 0,
          "fail": False,
          "quote": {
              "NVDA": {
                  "symbol": "NVDA", "price": 140.0, "prevClose": 135.0, "tradeDate": "2026-12-28",
                  "extPrice": 142.50, "extBasePrice": 140.0, "extSession": "post",
                  "extTime": "2026-12-28T22:00:00Z", "extDate": "2026-12-28",
                  "extNextTradeDate": "2026-12-29", "extSource": "cnbc",
              }
          },
      }

      def _fake_fetcher(_syms: list[str]) -> dict[str, object]:
        state["calls"] += 1
        if state["fail"]:
          raise TimeoutError("simulated CNBC timeout")
        return dict(state["quote"])

      mgr = ExtQuoteAutoSyncManager(
          store, quote_fetcher=_fake_fetcher, poll_interval_sec=0.02, clock_fn=lambda: fake_now[0]
      )
      try:
        self.assertEqual(mgr.public_status()["autoSyncMinutes"], 5)
        mgr.start_auto_sync()

        # Advance 6s -> initial extended-hours tick runs automatically
        fake_now[0] += 6.0
        deadline = time.time() + 3.0
        while state["calls"] < 1 and time.time() < deadline:
          time.sleep(0.02)
        self.assertGreaterEqual(state["calls"], 1)
        _, snap1 = store.snapshot()
        self.assertAlmostEqual(snap1["positions"][0]["extPrice"], 142.50, places=2)
        self.assertAlmostEqual(snap1["positions"][0]["extGain"], 250.0, places=2)

        # Change cadence to 2m -> persists to vault.json
        st_cfg, _ = mgr.set_interval_minutes(2)
        self.assertEqual(st_cfg["autoSyncMinutes"], 2)
        self.assertTrue(st_cfg["enabled"])
        self.assertEqual(json.loads(vpath.read_text(encoding="utf-8"))["settings"]["extQuoteAutoSyncMinutes"], 2)

        # Simulate transient network error on next 2m tick -> thread survives & backs off 30s
        prev_calls = state["calls"]
        state["fail"] = True
        fake_now[0] += 125.0
        deadline = time.time() + 3.0
        while state["calls"] <= prev_calls and time.time() < deadline:
          time.sleep(0.02)
        deadline = time.time() + 2.0
        while mgr.public_status()["consecutiveErrors"] < 1 and time.time() < deadline:
          time.sleep(0.02)
        st_err = mgr.public_status()
        self.assertEqual(st_err["consecutiveErrors"], 1)
        self.assertIn("simulated CNBC timeout", str(st_err["lastError"]))

        # Auto-recover after 35s backoff with updated quote $145.00
        prev_calls = state["calls"]
        state["fail"] = False
        state["quote"] = {
            "NVDA": {
                "symbol": "NVDA", "price": 140.0, "prevClose": 135.0, "tradeDate": "2026-12-28",
                "extPrice": 145.00, "extBasePrice": 140.0, "extSession": "post",
                "extTime": "2026-12-28T22:05:00Z", "extDate": "2026-12-28",
                "extNextTradeDate": "2026-12-29", "extSource": "cnbc",
            }
        }
        fake_now[0] += 35.0
        deadline = time.time() + 3.0
        while state["calls"] <= prev_calls and time.time() < deadline:
          time.sleep(0.02)
        deadline = time.time() + 2.0
        while mgr.public_status()["consecutiveErrors"] != 0 and time.time() < deadline:
          time.sleep(0.02)
        _, snap2 = store.snapshot()
        self.assertAlmostEqual(snap2["positions"][0]["extPrice"], 145.00, places=2)
        self.assertAlmostEqual(snap2["positions"][0]["extGain"], 500.0, places=2)
        self.assertIsNone(mgr.public_status()["lastError"])

        # Transition into regular market hours (Tue 10:30 ET): clears stale ext* fields once, then waits for 16:00 ET
        prev_calls = state["calls"]
        state["quote"] = {
            "NVDA": {"symbol": "NVDA", "price": 146.0, "prevClose": 140.0, "tradeDate": "2026-12-29"}
        }
        fake_now[0] = dt.datetime(2026, 12, 29, 10, 30, tzinfo=et).timestamp()
        deadline = time.time() + 3.0
        while state["calls"] <= prev_calls and time.time() < deadline:
          time.sleep(0.02)
        deadline = time.time() + 2.0
        while "extPrice" in store.snapshot()[1]["positions"][0] and time.time() < deadline:
          time.sleep(0.02)
        _, snap3 = store.snapshot()
        self.assertNotIn("extPrice", snap3["positions"][0])
        st_reg = mgr.public_status()
        self.assertTrue(st_reg["inRegularMarket"])
        self.assertFalse(st_reg["inExtendedWindow"])
        self.assertEqual(str(st_reg["nextSyncAt"]), "2026-12-29T21:00:00Z")  # 16:00 ET = 21:00 UTC

        # Turning off (0) disables auto-sync cleanly
        st_off, _ = mgr.set_interval_minutes(0)
        self.assertFalse(st_off["enabled"])
        self.assertIsNone(st_off["nextSyncAt"])
      finally:
        mgr.stop_auto_sync()

      # 3. Verify HTTP endpoints (/api/quotes/status, /api/quotes/config, /api/quotes/refresh) & backup/restore persistence
      html_file = build_html(tmp / "networth_dashboard.html")
      srv = create_server(
          host="127.0.0.1", port=0, html_path=html_file,
          vault_path=vpath, imports_dir=tmp / "imp", archive_dir=tmp / "arch",
          snaptrade_config_path=tmp / "st.json", plaid_config_path=tmp / "pl.json",
          ai_config_path=tmp / "ai.json", quote_fetcher=_fake_fetcher,
      )
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base = f"http://127.0.0.1:{srv.server_address[1]}"
      try:
        with urllib.request.urlopen(f"{base}/api/quotes/status", timeout=5) as r:
          st_get = json.loads(r.read().decode("utf-8"))
        self.assertEqual(st_get["autoSyncMinutes"], 0)
        self.assertFalse(st_get["enabled"])

        # Set to 10 minutes via POST /api/quotes/config
        req = urllib.request.Request(
            f"{base}/api/quotes/config",
            data=json.dumps({"autoSyncMinutes": 10}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
          st_post = json.loads(r.read().decode("utf-8"))
        self.assertTrue(st_post["ok"])
        self.assertEqual(st_post["extQuotes"]["autoSyncMinutes"], 10)
        self.assertEqual(VaultStore(vpath).snapshot()[1]["settings"]["extQuoteAutoSyncMinutes"], 10)

        # Manual POST /api/quotes/refresh returns extQuotes and records lastSyncAt
        req_ref = urllib.request.Request(
            f"{base}/api/quotes/refresh",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(req_ref, timeout=5) as r:
          ref_res = json.loads(r.read().decode("utf-8"))
        self.assertTrue(ref_res["ok"])
        self.assertIsNotNone(ref_res["extQuotes"]["lastSyncAt"])

        # Export full backup, change to 0, restore backup -> restores 10m cleanly!
        req_exp = urllib.request.Request(
            f"{base}/api/backup/export",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(req_exp, timeout=5) as r:
          backup_bundle = json.loads(r.read().decode("utf-8"))["backup"]
        req0 = urllib.request.Request(
            f"{base}/api/quotes/config",
            data=json.dumps({"autoSyncMinutes": 0}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": base},
        )
        urllib.request.urlopen(req0, timeout=5).read()
        self.assertEqual(srv.ext_quote_mgr.public_status()["autoSyncMinutes"], 0)

        req_res = urllib.request.Request(
            f"{base}/api/backup/restore",
            data=json.dumps(backup_bundle).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(req_res, timeout=5) as r:
          res_bk = json.loads(r.read().decode("utf-8"))
        self.assertTrue(res_bk["ok"])
        self.assertEqual(srv.ext_quote_mgr.public_status()["autoSyncMinutes"], 10)
      finally:
        srv.shutdown()
        srv.server_close()

  def test_401k_csv_cusip_vs_snaptrade_ticker_account_dedup_and_linking(self) -> None:
    """Fidelity 401(k) CSV uses 5-digit plan ID + nickname + CUSIP (75596 / YINJUN 401K / 72200B102)
    while SnapTrade Akoya uses 10-digit ID + plan name + ticker (2106422374 / LENOVO SAVINGS PLAN / PAFP).
    Verify upfront linking, CUSIP->ticker canonicalization, retroactive self-heal on load, reverse-order
    sync, future post-rebalance altAccountIds matching, and zero false-positive merges."""
    from py.fidelity_parser import (
        deduplicate_cross_provider_accounts,
        merge_parsed_into_vault,
        parse_positions_csv,
    )
    from py.server import VaultStore
    from py.state_schema import compute_holdings_signature, empty_vault

    csv_401k = """Account Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar,Today's Gain/Loss Percent,Total Gain/Loss Dollar,Total Gain/Loss Percent,Percent Of Account,Cost Basis Total,Average Cost Basis,Type
75596,YINJUN 401K,72200B102,PIMCO STABLE INC II,4788.159,$112.08,+$0.06,"$536,656.86",--,--,+$766.22,+0.14%,100.00%,"$535,890.64",$111.92,Cash

"Date downloaded Dec-29-2026"
"""
    snap_401k_pos = [{
        "accountId": "2106422374", "accountName": "LENOVO SAVINGS PLAN", "symbol": "PAFP",
        "description": "PIMCO STABLE INC II", "quantity": 4788.159, "lastPrice": 112.08,
        "lastPriceChange": 0.06, "currentValue": 536656.86, "costBasis": 536656.86,
        "avgCost": 112.08, "dayGain": 287.29, "dayGainPct": 0.05, "totalGain": 0.0,
        "totalGainPct": 0.0, "assetClass": "US Equities", "isCoreCash": False,
        "asOf": "2026-12-29", "prevClose": 112.02,
    }]
    snap_sig = compute_holdings_signature(snap_401k_pos)

    def _make_base_snap_vault() -> dict[str, object]:
      v = empty_vault()
      v["accounts"] = {
          "2106422374": {
              "id": "2106422374", "snapTradeId": "st-lenovo-401k", "number": "2106422374",
              "maskedNumber": "****2374", "name": "LENOVO SAVINGS PLAN", "type": "401(k)",
              "taxBucket": "tax_deferred", "institution": "Fidelity",
              "currentValue": 536656.86, "cashValue": 0.0, "investedValue": 536656.86,
              "costBasis": 536656.86, "dayGain": 287.29, "totalGain": 0.0,
              "dayPrevDate": "2026-12-28", "dayGainSource": "balance_history",
              "asOf": "2026-12-29", "positionsSource": "snaptrade_api", "positionsSig": snap_sig,
          },
          # Two distinct Citi CDs with identical $250k balance — MUST NEVER merge!
          "CITI_CD_1": {
              "id": "CITI_CD_1", "snapTradeId": "st-cd-1", "number": "XXXX8522",
              "name": "CD 8522", "type": "CD", "taxBucket": "cash", "institution": "Citi",
              "currentValue": 250000.0, "cashValue": 250000.0, "investedValue": 0.0, "asOf": "2026-12-29",
          },
          "CITI_CD_2": {
              "id": "CITI_CD_2", "snapTradeId": "st-cd-2", "number": "XXXX8506",
              "name": "CD 8506", "type": "CD", "taxBucket": "cash", "institution": "Citi",
              "currentValue": 250000.0, "cashValue": 250000.0, "investedValue": 0.0, "asOf": "2026-12-29",
          },
      }
      v["positions"] = [dict(snap_401k_pos[0])]
      v["balanceHistory"] = [
          {"date": "2026-12-28", "accountId": "2106422374", "balance": 536369.57, "source": "snaptrade_api"},
          {"date": "2026-12-29", "accountId": "2106422374", "balance": 536656.86, "source": "snaptrade_api"},
      ]
      return v

    # 1. Upfront linking: SnapTrade first -> Fidelity Positions CSV second (no duplicate shell created!)
    v1 = _make_base_snap_vault()
    parsed_csv = parse_positions_csv(csv_401k, "Portfolio_Positions_Dec-29-2026.csv")
    sum1 = merge_parsed_into_vault(v1, parsed_csv)
    self.assertEqual(sum1["accountsLinked"], 1)
    self.assertNotIn("75596", v1["accounts"])
    self.assertEqual(len(v1["accounts"]), 3)
    a210 = v1["accounts"]["2106422374"]
    self.assertIn("75596", a210["altAccountIds"])
    self.assertEqual(a210["symbolAliases"].get("72200B102"), "PAFP")
    self.assertFalse(a210["csvOverrideChangedHoldings"])
    self.assertAlmostEqual(a210["dayGain"], 287.29, places=2)
    self.assertAlmostEqual(a210["totalGain"], 766.22, places=2)
    p210 = [p for p in v1["positions"] if p["accountId"] == "2106422374"]
    self.assertEqual(len(p210), 1)
    self.assertEqual(p210[0]["symbol"], "PAFP")
    self.assertEqual(p210[0]["cusip"], "72200B102")
    self.assertAlmostEqual(p210[0]["dayGain"], 287.29, places=2)

    # 1b. Future CSV after user completely swaps 401(k) holding (PAFP -> FXAIX) STILL links via altAccountIds!
    csv_401k_rebal = """Account Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar,Today's Gain/Loss Percent,Total Gain/Loss Dollar,Total Gain/Loss Percent,Percent Of Account,Cost Basis Total,Average Cost Basis,Type
75596,YINJUN 401K,FXAIX,FIDELITY 500 INDEX,2500,$215.00,+$1.00,"$537,500.00",+$2500.00,+0.47%,"$5,000.00",+0.94%,100.00%,"$532,500.00",$213.00,Cash

"Date downloaded Dec-30-2026"
"""
    merge_parsed_into_vault(v1, parse_positions_csv(csv_401k_rebal, "Portfolio_Positions_Dec-30-2026.csv"))
    self.assertNotIn("75596", v1["accounts"])
    self.assertEqual(len(v1["accounts"]), 3)
    self.assertTrue(v1["accounts"]["2106422374"]["csvOverrideChangedHoldings"])
    self.assertEqual([p["symbol"] for p in v1["positions"] if p["accountId"] == "2106422374"], ["FXAIX"])

    # 2. Retroactive self-heal on VaultStore load (already-duplicated vault with BOTH 75596 & 2106422374)
    v2 = _make_base_snap_vault()
    v2["accounts"]["75596"] = {
        "id": "75596", "number": "75596", "maskedNumber": "•••5596", "name": "YINJUN 401K",
        "type": "401(k)", "taxBucket": "tax_deferred", "institution": "Fidelity",
        "currentValue": 536656.86, "cashValue": 0.0, "investedValue": 536656.86,
        "costBasis": 535890.64, "dayGain": 0.0, "dayGainSource": "broker", "totalGain": 766.22,
        "asOf": "2026-12-29", "positionsSource": "positions_csv",
    }
    v2["positions"].append({
        "accountId": "75596", "accountName": "YINJUN 401K", "symbol": "72200B102",
        "description": "PIMCO STABLE INC II", "quantity": 4788.159, "lastPrice": 112.08,
        "lastPriceChange": 0.06, "currentValue": 536656.86, "costBasis": 535890.64,
        "avgCost": 111.92, "dayGain": 0.0, "totalGain": 766.22, "totalGainPct": 0.14,
        "assetClass": "US Equities", "isCoreCash": False, "asOf": "2026-12-29",
    })
    v2["balanceHistory"].append(
        {"date": "2026-12-29", "accountId": "75596", "balance": 536656.86, "source": "positions_csv"}
    )
    v2["settings"]["holdingClassOverrides"] = {"75596|72200B102": "Fixed Income", "72200B102": "Fixed Income"}
    with tempfile.TemporaryDirectory() as td:
      vp = Path(td) / "vault.json"
      vp.write_text(json.dumps(v2), encoding="utf-8")
      store = VaultStore(vp)
      _, healed = store.snapshot()
      self.assertNotIn("75596", healed["accounts"])
      self.assertEqual(len(healed["accounts"]), 3)
      self.assertIn("CITI_CD_1", healed["accounts"])
      self.assertIn("CITI_CD_2", healed["accounts"])
      h210 = healed["accounts"]["2106422374"]
      self.assertIn("75596", h210["altAccountIds"])
      self.assertEqual(h210["symbolAliases"].get("72200B102"), "PAFP")
      self.assertAlmostEqual(h210["costBasis"], 535890.64, places=2)
      self.assertAlmostEqual(h210["totalGain"], 766.22, places=2)
      self.assertAlmostEqual(h210["dayGain"], 287.29, places=2)
      hp210 = [p for p in healed["positions"] if p["accountId"] == "2106422374"]
      self.assertEqual(len(hp210), 1)
      self.assertEqual(hp210[0]["symbol"], "PAFP")
      self.assertEqual(hp210[0]["cusip"], "72200B102")
      self.assertAlmostEqual(hp210[0]["totalGain"], 766.22, places=2)
      # Holding class override remapped cleanly from 75596|72200B102 -> 2106422374|PAFP & 72200B102 -> PAFP!
      self.assertEqual(healed["settings"]["holdingClassOverrides"].get("2106422374|PAFP"), "Fixed Income")
      self.assertEqual(healed["settings"]["holdingClassOverrides"].get("PAFP"), "Fixed Income")
      bh_29 = [b for b in healed["balanceHistory"] if b["date"] == "2026-12-29" and b["accountId"] in ("75596", "2106422374")]
      self.assertEqual(len(bh_29), 1)
      # Strictly idempotent
      self.assertEqual(deduplicate_cross_provider_accounts(healed), 0)

    # 3. Reverse order: CSV imported first -> SnapTrade syncs later -> unified into 1 account with zero double-count
    v3 = empty_vault()
    merge_parsed_into_vault(v3, parse_positions_csv(csv_401k, "Portfolio_Positions_Dec-29-2026.csv"))
    self.assertIn("75596", v3["accounts"])
    snap_parsed = {
        "kind": "snaptrade_api",
        "asOf": "2026-12-29",
        "accounts": {"2106422374": dict(_make_base_snap_vault()["accounts"]["2106422374"])},
        "positions": [dict(snap_401k_pos[0])],
        "balanceHistory": [{"date": "2026-12-29", "accountId": "2106422374", "balance": 536656.86, "source": "snaptrade_api"}],
        "transactions": [],
        "orders": [],
    }
    merge_parsed_into_vault(v3, snap_parsed)
    self.assertEqual(len(v3["accounts"]), 1)
    self.assertAlmostEqual(sum(float(a["currentValue"]) for a in v3["accounts"].values()), 536656.86, places=2)

  def test_cd_position_zero_profit_like_cash_across_snaptrade_csv_and_repair(self) -> None:
    """Brokered CDs (e.g. 69355NPP4 — PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US) must
    report 0% / $0.00 unrealized & day profit just like cash across SnapTrade sync, Positions CSV,
    and retroactive VaultStore self-healing, with zero false positives on regular stocks/ETFs."""
    from py.fidelity_parser import parse_positions_csv
    from py.server import VaultStore
    from py.snaptrade_client import fetch_and_normalize_snaptrade, repair_snaptrade_vault_anomalies
    from py.state_schema import empty_vault, is_cd_position

    # 1. Classifier precision (true positives + zero false positives)
    self.assertTrue(is_cd_position("69355NPP4", "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US", "other"))
    self.assertTrue(is_cd_position("46661FJ34", "JPMORGAN CHASE BK CD 4.65% 09/15/26", "bond"))
    self.assertTrue(is_cd_position("CUSTOMCD", "CERTIFICATE OF DEPOSIT 5.0%", "other"))
    self.assertFalse(is_cd_position("MCD", "MCDONALDS CORP", "stock"))
    self.assertFalse(is_cd_position("CDNS", "CADENCE DESIGN SYSTEMS INC", "stock"))
    self.assertFalse(is_cd_position("BCD", "ABRDN BLOOMBERG ALL COMMODITY ETF", "etf"))
    self.assertFalse(is_cd_position("CORE", "FDIC-INSURED DEPOSIT SWEEP", "cash"))

    # 2. SnapTrade live sync normalizes par-quoted CD (avgCost=$1 vs $100 par) to 0% / $0.00 profit
    class _FakeCdClient:
      def list_authorizations(self, _u, _s):
        return [{"id": "auth-schwab", "brokerage": {"display_name": "Charles Schwab"}}]

      def list_accounts(self, _u, _s):
        return [{
            "id": "st-schwab-401k",
            "brokerage_authorization": "auth-schwab",
            "institution_name": "Charles Schwab",
            "name": "401K",
            "number": "8CD81D92",
            "type": "401(k)",
            "status": "open",
        }]

      def get_account_balances(self, _aid, _u, _s):
        return {"cash": 0.0, "net_value": 558337.50}

      def get_account_positions(self, _aid, _u, _s):
        return [
            {
                "symbol": {"symbol": {"symbol": "69355NPP4", "description": "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US", "type": {"code": "other"}}},
                "units": 5000.0,
                "price": 99.9428,
                "average_purchase_price": 1.0,
                "cash_equivalent": False,
            },
            {
                "symbol": {"symbol": {"symbol": "TSLZ", "description": "T-REX 2X Inverse Tesla", "type": {"code": "etf"}}},
                "units": 7057.12,
                "price": 8.307,
                "average_purchase_price": 8.2895,
                "cash_equivalent": False,
            },
        ]

      def get_account_transactions(self, _aid, _u, _s, **_kw):
        return []

      def get_account_orders(self, _aid, _u, _s, **_kw):
        return []

      def get_account_balance_history(self, _aid, _u, _s, **_kw):
        return []

    parsed_st = fetch_and_normalize_snaptrade(_FakeCdClient(), enrich_quotes=False)
    cd_p = next(p for p in parsed_st["positions"] if p["symbol"] == "69355NPP4")
    self.assertAlmostEqual(cd_p["currentValue"], 499714.0, places=2)
    self.assertAlmostEqual(cd_p["costBasis"], 499714.0, places=2)
    self.assertAlmostEqual(cd_p["totalGain"], 0.0, places=2)
    self.assertAlmostEqual(cd_p["totalGainPct"], 0.0, places=2)
    self.assertAlmostEqual(cd_p["dayGain"], 0.0, places=2)
    acct_st = next(iter(parsed_st["accounts"].values()))
    # Parent account totalGain reflects ONLY TSLZ (~$123.50), NOT bogus +$494,714 CD gain!
    self.assertLess(abs(acct_st["totalGain"] - 123.50), 1.0)

    # 3. Fidelity Positions CSV also normalizes brokered CD to 0% profit
    csv_cd = """Account Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar,Today's Gain/Loss Percent,Total Gain/Loss Dollar,Total Gain/Loss Percent,Percent Of Account,Cost Basis Total,Average Cost Basis,Type
1140838769,JING IRA,69355NPP4,PNC BANK NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US,5000,$99.94,-$0.05,"$499,714.00",-$250.00,-0.05%,"+$494,714.00",+9894.28%,100.00%,"$5,000.00",$1.00,Cash

"Date downloaded Dec-29-2026"
"""
    parsed_csv = parse_positions_csv(csv_cd, "Portfolio_Positions_Dec-29-2026.csv")
    csv_cd_p = parsed_csv["positions"][0]
    self.assertAlmostEqual(csv_cd_p["totalGain"], 0.0, places=2)
    self.assertAlmostEqual(csv_cd_p["totalGainPct"], 0.0, places=2)
    self.assertAlmostEqual(csv_cd_p["dayGain"], 0.0, places=2)
    self.assertAlmostEqual(csv_cd_p["costBasis"], 499714.0, places=2)

    # 4. Retroactive VaultStore self-heal repairs existing bogus +$494,714 CD & parent account totals idempotently
    v = empty_vault()
    v["accounts"]["SCHWAB_401K"] = {
        "id": "SCHWAB_401K", "name": "401K", "institution": "Charles Schwab", "type": "401(k)",
        "taxBucket": "tax_deferred", "currentValue": 558337.50, "cashValue": 499714.0,
        "investedValue": 58623.50, "costBasis": 63500.0, "totalGain": 494837.50, "dayGain": 0.0,
        "asOf": "2026-12-29",
    }
    v["positions"] = [
        {
            "accountId": "SCHWAB_401K", "accountName": "401K", "symbol": "69355NPP4",
            "description": "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US",
            "quantity": 5000.0, "lastPrice": 99.9428, "currentValue": 499714.0,
            "costBasis": 5000.0, "avgCost": 1.0, "totalGain": 494714.0, "totalGainPct": 9894.28,
            "dayGain": 0.0, "dayGainPct": 0.0, "assetClass": "Cash & Core", "isCoreCash": False, "asOf": "2026-12-29",
        },
        {
            "accountId": "SCHWAB_401K", "accountName": "401K", "symbol": "TSLZ",
            "description": "T-REX 2X Inverse Tesla", "quantity": 7057.12, "lastPrice": 8.307,
            "currentValue": 58623.50, "costBasis": 58500.0, "avgCost": 8.2895,
            "totalGain": 123.50, "totalGainPct": 0.21, "dayGain": 0.0, "dayGainPct": 0.0,
            "assetClass": "US Index & ETFs", "isCoreCash": False, "asOf": "2026-12-29",
        },
    ]
    with tempfile.TemporaryDirectory() as td:
      vp = Path(td) / "vault.json"
      vp.write_text(json.dumps(v), encoding="utf-8")
      store = VaultStore(vp)
      _, healed = store.snapshot()
      h_cd = next(p for p in healed["positions"] if p["symbol"] == "69355NPP4")
      self.assertAlmostEqual(h_cd["totalGain"], 0.0, places=2)
      self.assertAlmostEqual(h_cd["totalGainPct"], 0.0, places=2)
      self.assertAlmostEqual(h_cd["costBasis"], 499714.0, places=2)
      self.assertAlmostEqual(healed["accounts"]["SCHWAB_401K"]["totalGain"], 123.50, places=2)
      self.assertAlmostEqual(healed["accounts"]["SCHWAB_401K"]["costBasis"], 558214.0, places=2)
      rep2 = repair_snaptrade_vault_anomalies(healed)
      self.assertEqual(rep2["bankingFixed"], 0)

  def test_nw_trajectory_custom_period_and_account_selection_settings(self) -> None:
    """Verify nwPeriodMode, nwDateStart, nwDateEnd, nwAccountIds sanitize, persist & remap on merge."""
    from py.state_schema import sanitize_spending_category_settings
    from py.fidelity_parser import deduplicate_cross_provider_accounts

    s = {
        "nwPeriodMode": "custom",
        "nwDateStart": "2026-03-01",
        "nwDateEnd": "2026-09-15",
        "nwAccountIds": ["A1", "A2", "A1", "", "  A3  "],
    }
    sanitize_spending_category_settings(s)
    self.assertEqual(s["nwPeriodMode"], "CUSTOM")
    self.assertEqual(s["nwDateStart"], "2026-03-01")
    self.assertEqual(s["nwDateEnd"], "2026-09-15")
    self.assertEqual(s["nwAccountIds"], ["A1", "A2", "A3"])

    s_bad = {
        "nwPeriodMode": "INVALID_MODE",
        "nwDateStart": "not-a-date",
        "nwDateEnd": "2026/01/01",
        "nwAccountIds": "not-a-list",
    }
    sanitize_spending_category_settings(s_bad)
    self.assertEqual(s_bad["nwPeriodMode"], "GLOBAL")
    self.assertEqual(s_bad["nwDateStart"], "")
    self.assertEqual(s_bad["nwDateEnd"], "")
    self.assertIsNone(s_bad["nwAccountIds"])

    # Account merge remaps nwAccountIds cleanly without duplicates
    v = empty_vault()
    v["accounts"]["2106422374"] = {
        "id": "2106422374", "snapTradeId": "st-1", "name": "LENOVO SAVINGS PLAN",
        "institution": "Fidelity", "type": "401(k)", "taxBucket": "tax_deferred",
        "currentValue": 500000.0, "asOf": "2026-12-29",
    }
    v["accounts"]["75596"] = {
        "id": "75596", "name": "YINJUN 401K", "institution": "Fidelity",
        "type": "401(k)", "taxBucket": "tax_deferred",
        "currentValue": 500000.0, "asOf": "2026-12-29",
    }
    v["positions"] = [
        {"accountId": "2106422374", "accountName": "LENOVO SAVINGS PLAN", "symbol": "PAFP", "description": "PIMCO STABLE INC II", "quantity": 4500.0, "lastPrice": 111.11, "currentValue": 500000.0, "asOf": "2026-12-29"},
        {"accountId": "75596", "accountName": "YINJUN 401K", "symbol": "72200B102", "description": "PIMCO STABLE INC II", "quantity": 4500.0, "lastPrice": 111.11, "currentValue": 500000.0, "asOf": "2026-12-29"},
    ]
    v["settings"]["nwAccountIds"] = ["75596", "2106422374", "OTHER_ID"]
    deduplicate_cross_provider_accounts(v)
    self.assertEqual(v["settings"]["nwAccountIds"], ["2106422374", "OTHER_ID"])

  def test_fidelity_csv_override_survives_post_close_price_move_and_newer_broker_sync(self) -> None:
    """Delayed Fidelity SnapTrade sync after market close (newer brokerSyncedAt + moved equity
    market prices on stale YINN/ETHT/SOXX shares) must NEVER clobber fresher intraday Positions
    CSV holdings (TSLZ/ETHD/PENDING), while smoothly transitioning once Akoya settles overnight."""
    from py.fidelity_parser import merge_parsed_into_vault, parse_positions_csv
    from py.state_schema import compute_holdings_signature, empty_vault

    today_s = "2026-12-29"
    next_s = "2026-12-30"
    stale_pos = [
        {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "YINN", "quantity": 2634.0, "lastPrice": 19.40, "currentValue": 51099.60, "isCoreCash": False, "asOf": today_s},
        {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "ETHT", "quantity": 8977.0, "lastPrice": 5.70, "currentValue": 51168.90, "isCoreCash": False, "asOf": today_s},
        {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "SOXX", "quantity": 7906.0, "lastPrice": 141.50, "currentValue": 1118699.00, "isCoreCash": False, "asOf": today_s},
        {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "CASH", "quantity": 56.04, "lastPrice": 1.0, "currentValue": 56.04, "isCoreCash": True, "asOf": today_s},
    ]
    stale_sig = compute_holdings_signature(stale_pos)

    v = empty_vault()
    v["accounts"] = {
        "1140838769": {
            "id": "1140838769", "number": "226231659", "name": "JING IRA", "institution": "Fidelity",
            "institutionFreshness": "delayed", "brokerSyncedAt": "2026-12-29T16:07:19Z",
            "positionsSource": "snaptrade_api", "positionsSig": stale_sig,
            "type": "Traditional IRA", "taxBucket": "tax_deferred", "snapTradeId": "st-ira",
            "currentValue": 1221023.54, "cashValue": 56.04, "investedValue": 1220967.50, "asOf": today_s,
        },
        "680852027": {
            "id": "680852027", "number": "263132458", "name": "JING HSA", "institution": "Fidelity",
            "institutionFreshness": "delayed", "brokerSyncedAt": "2026-12-29T16:07:19Z",
            "positionsSource": "snaptrade_api", "positionsSig": compute_holdings_signature([
                {"symbol": "VOO", "quantity": 100.0, "isCoreCash": False},
            ]),
            "type": "HSA", "taxBucket": "hsa", "snapTradeId": "st-hsa",
            "currentValue": 50500.0, "cashValue": 500.0, "investedValue": 50000.0, "asOf": today_s,
        },
    }
    v["positions"] = list(stale_pos) + [
        {"accountId": "680852027", "accountName": "JING HSA", "symbol": "VOO", "quantity": 100.0, "lastPrice": 500.0, "currentValue": 50000.0, "isCoreCash": False, "asOf": today_s},
        {"accountId": "680852027", "accountName": "JING HSA", "symbol": "FDRXX", "quantity": 500.0, "lastPrice": 1.0, "currentValue": 500.0, "isCoreCash": True, "asOf": today_s},
    ]
    v["balanceHistory"] = [
        {"date": "2026-12-28", "accountId": "1140838769", "balance": 1200000.0, "source": "snaptrade_api"},
        {"date": today_s, "accountId": "1140838769", "balance": 1221023.54, "source": "snaptrade_api"},
        {"date": "2026-12-28", "accountId": "680852027", "balance": 50500.0, "source": "snaptrade_api"},
    ]

    # 1. User uploads intraday Fidelity Positions CSV at 16:32Z:
    #    - JING IRA rotated YINN/ETHT/SOXX -> TSLZ/ETHD + $1.10M Pending Activity
    #    - JING HSA kept identical VOO shares, received +$5,000 cash deposit (cash-only change on equity acct)
    csv_txt = """Account number,Account name,Symbol,Description,Quantity,Last price,Last price change,Current value,Today's gain/loss dollar,Today's gain/loss percent,Total gain/loss dollar,Total gain/loss percent,Percent of account,Cost basis total,Average cost basis,Type
226231659,JING IRA,CORE**,FDIC-INSURED DEPOSIT SWEEP,,,,$56.04,,,,,0.00%,,,Cash,
226231659,JING IRA,TSLZ,T-REX 2X INVERSE,7137.767,$8.3074,+$0.0274,$59296.28,+$196.28,+0.33%,+$196.28,+0.33%,4.87%,$59100.00,$8.28,Cash,
226231659,JING IRA,ETHD,PROSHARES ULTRASHORT ETHER,1161.055,$50.89,+$0.91,$59086.08,-$128.09,-0.22%,-$128.09,-0.22%,4.85%,$59214.17,$51.00,Cash,
226231659,JING IRA,Pending activity,,,,,$1099943.99,,,,,,,,,
263132458,JING HSA,VOO,VANGUARD S&P 500,100,$505.00,+$5.00,$50500.00,+$500.00,+1.00%,+$5500.00,+12.22%,90.18%,$45000.00,$450.00,Cash,
263132458,JING HSA,FDRXX**,FIDELITY CASH RESERVES,,,,$5500.00,,,,,9.82%,,,Cash,

"Date downloaded Dec-29-2026 11:32 a.m ET"
"""
    parsed_csv = parse_positions_csv(csv_txt, "Portfolio_Positions_Dec-29-2026.csv")
    merge_parsed_into_vault(v, parsed_csv)
    v["accounts"]["1140838769"]["csvOverrideAt"] = "2026-12-29T16:32:42Z"
    v["accounts"]["680852027"]["csvOverrideAt"] = "2026-12-29T16:32:42Z"
    self.assertEqual(v["accounts"]["1140838769"]["positionsSource"], "positions_csv")
    self.assertTrue(v["accounts"]["1140838769"]["csvOverrideChangedHoldings"])
    self.assertTrue(v["accounts"]["680852027"]["csvOverrideChangedHoldings"])

    # 2. Post-close SnapTrade sync at 21:06Z: brokerSyncedAt is NEWER (19:34Z > 16:32Z) AND
    #    market prices of stale YINN/ETHT/SOXX dropped by -$14,000 ($1,221,023 -> $1,207,041),
    #    and VOO moved +$800 ($50,500 -> $51,300) while stale cash is still $500.
    #    BOTH accounts MUST keep their fresher CSV holdings!
    post_close_stale = {
        "kind": "snaptrade_api",
        "filename": "SnapTrade Sync (2026-12-29)",
        "asOf": today_s,
        "accounts": {
            "1140838769": {
                "id": "1140838769", "name": "JING IRA", "institution": "Fidelity",
                "institutionFreshness": "delayed", "brokerSyncedAt": "2026-12-29T19:34:20Z",
                "positionsSource": "snaptrade_api", "positionsSig": stale_sig,
                "type": "Traditional IRA", "taxBucket": "tax_deferred", "snapTradeId": "st-ira",
                "currentValue": 1207041.38, "cashValue": 58.12, "investedValue": 1206983.26, "asOf": today_s,
            },
            "680852027": {
                "id": "680852027", "name": "JING HSA", "institution": "Fidelity",
                "institutionFreshness": "delayed", "brokerSyncedAt": "2026-12-29T19:34:21Z",
                "positionsSource": "snaptrade_api", "positionsSig": v["accounts"]["680852027"]["csvOverrideSnapSig"],
                "type": "HSA", "taxBucket": "hsa", "snapTradeId": "st-hsa",
                "currentValue": 51300.0, "cashValue": 500.0, "investedValue": 50800.0, "asOf": today_s,
            },
        },
        "positions": [
            {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "YINN", "quantity": 2634.0, "lastPrice": 19.11, "currentValue": 50335.74, "isCoreCash": False, "asOf": today_s},
            {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "ETHT", "quantity": 8977.0, "lastPrice": 5.575, "currentValue": 50046.78, "isCoreCash": False, "asOf": today_s},
            {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "SOXX", "quantity": 7906.0, "lastPrice": 139.97, "currentValue": 1106602.82, "isCoreCash": False, "asOf": today_s},
            {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "CASH", "quantity": 58.12, "lastPrice": 1.0, "currentValue": 58.12, "isCoreCash": True, "asOf": today_s},
            {"accountId": "680852027", "accountName": "JING HSA", "symbol": "VOO", "quantity": 100.0, "lastPrice": 508.0, "currentValue": 50800.0, "isCoreCash": False, "asOf": today_s},
            {"accountId": "680852027", "accountName": "JING HSA", "symbol": "FDRXX", "quantity": 500.0, "lastPrice": 1.0, "currentValue": 500.0, "isCoreCash": True, "asOf": today_s},
        ],
        "balanceHistory": [
            {"date": today_s, "accountId": "1140838769", "balance": 1207041.38, "cash": 58.12, "invested": 1206983.26, "source": "snaptrade_api"},
            {"date": today_s, "accountId": "680852027", "balance": 51300.0, "cash": 500.0, "invested": 50800.0, "source": "snaptrade_api"},
        ],
    }
    sum_post = merge_parsed_into_vault(v, post_close_stale)
    self.assertIn("1140838769", sum_post["preservedCsvAccounts"])
    self.assertIn("680852027", sum_post["preservedCsvAccounts"])
    ira_syms = {p["symbol"] for p in v["positions"] if p["accountId"] == "1140838769" and not p["isCoreCash"]}
    self.assertEqual(ira_syms, {"TSLZ", "ETHD"})
    self.assertAlmostEqual(v["accounts"]["1140838769"]["currentValue"], 1218382.39, places=2)
    self.assertAlmostEqual(v["accounts"]["680852027"]["cashValue"], 5500.0, places=2)

    # 3. Next morning (Dec 30): Akoya settles overnight and returns TSLZ/ETHD on JING IRA and
    #    $5,500 cash on JING HSA -> both smoothly resume snaptrade_api!
    settled_ira_pos = [
        {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "TSLZ", "quantity": 7137.767, "lastPrice": 8.40, "currentValue": 59957.24, "isCoreCash": False, "asOf": next_s},
        {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "ETHD", "quantity": 1161.055, "lastPrice": 51.20, "currentValue": 59446.02, "isCoreCash": False, "asOf": next_s},
        {"accountId": "1140838769", "accountName": "JING IRA", "symbol": "CASH", "quantity": 1100000.03, "lastPrice": 1.0, "currentValue": 1100000.03, "isCoreCash": True, "asOf": next_s},
    ]
    settled_sync = {
        "kind": "snaptrade_api",
        "filename": f"SnapTrade Sync ({next_s})",
        "asOf": next_s,
        "accounts": {
            "1140838769": {
                "id": "1140838769", "name": "JING IRA", "institution": "Fidelity",
                "institutionFreshness": "delayed", "brokerSyncedAt": "2026-12-30T08:00:00Z",
                "positionsSource": "snaptrade_api", "positionsSig": compute_holdings_signature(settled_ira_pos),
                "type": "Traditional IRA", "taxBucket": "tax_deferred", "snapTradeId": "st-ira",
                "currentValue": 1219403.29, "cashValue": 1100000.03, "investedValue": 119403.26, "asOf": next_s,
            },
            "680852027": {
                "id": "680852027", "name": "JING HSA", "institution": "Fidelity",
                "institutionFreshness": "delayed", "brokerSyncedAt": "2026-12-30T08:00:00Z",
                "positionsSource": "snaptrade_api", "positionsSig": v["accounts"]["680852027"]["csvOverrideSnapSig"],
                "type": "HSA", "taxBucket": "hsa", "snapTradeId": "st-hsa",
                "currentValue": 56500.0, "cashValue": 5500.0, "investedValue": 51000.0, "asOf": next_s,
            },
        },
        "positions": settled_ira_pos + [
            {"accountId": "680852027", "accountName": "JING HSA", "symbol": "VOO", "quantity": 100.0, "lastPrice": 510.0, "currentValue": 51000.0, "isCoreCash": False, "asOf": next_s},
            {"accountId": "680852027", "accountName": "JING HSA", "symbol": "FDRXX", "quantity": 5500.0, "lastPrice": 1.0, "currentValue": 5500.0, "isCoreCash": True, "asOf": next_s},
        ],
        "balanceHistory": [
            {"date": next_s, "accountId": "1140838769", "balance": 1219403.29, "cash": 1100000.03, "invested": 119403.26, "source": "snaptrade_api"},
            {"date": next_s, "accountId": "680852027", "balance": 56500.0, "cash": 5500.0, "invested": 51000.0, "source": "snaptrade_api"},
        ],
    }
    sum_settled = merge_parsed_into_vault(v, settled_sync)
    self.assertEqual(sum_settled["preservedCsvAccounts"], [])
    self.assertEqual(v["accounts"]["1140838769"]["positionsSource"], "snaptrade_api")
    self.assertEqual(v["accounts"]["680852027"]["positionsSource"], "snaptrade_api")
    self.assertNotIn("csvOverrideStaleSigs", v["accounts"]["1140838769"])

  def test_networth_curve_par100_cd_position_vs_tx_mismatch_and_split_regression(self) -> None:
    """Comprehensive Net Worth curve integrity regression test covering:
    1. Live SnapTrade sync where a settled brokered CD (e.g. 69355NPP4) is reported in
       $100-par units in /positions (qty=5,000 @ $99.9428) vs $1-face units in /transactions
       (qty=500,000 @ raw $100), causing SnapTrade /balanceHistory to carry a -$49.5M phantom
       short on every date prior to purchase — simultaneously colliding with a closed par-quoted
       CD (+$44.55M inflation) AND a reverse split CUSIP change.
    2. Offline VaultStore/repair_snaptrade_vault_anomalies self-healing on an already-corrupted
       v3 vault (must repair both pre-split v3 points and post-split negative points idempotently).
    3. Unsettled intraday CD sell phantom short (CD absent from /positions while BUY is in /txs).
    4. Partial sell of a pos_par100 CD (both +$19.8M spike between buys/sells and -$29.7M cliff).
    5. Non-split account holding a pos_par100 CD.
    6. merge_parsed_into_vault guard blocking raw SnapTrade -$49M / +$45M corruption overwrites."""
    import datetime as dt
    from py.fidelity_parser import merge_parsed_into_vault
    from py.snaptrade_client import fetch_and_normalize_snaptrade, repair_snaptrade_vault_anomalies
    from py.state_schema import empty_vault

    # --- Case 1: Full live sync with ALL 3 colliding bugs (reverse split + closed par CD + open pos_par100 CD) ---
    # Exact dates anchored relative to today so future-date pruning never drops them
    today_d = dt.date.today()
    d_today = today_d.isoformat()
    d_buy_cd2 = (today_d - dt.timedelta(days=1)).isoformat()    # 2026-12-29 equivalent: BUY 500k 69355NPP4
    d_pre_cd2 = (today_d - dt.timedelta(days=5)).isoformat()    # 2026-12-25 equivalent: true=$596,372.07
    d_sell_cd1 = (today_d - dt.timedelta(days=9)).isoformat()   # 2026-12-21 equivalent: SELL 450k 46661FJ34 @ 96.47
    d_mid_cd1 = (today_d - dt.timedelta(days=10)).isoformat()   # 2026-12-20 equivalent: overlap CD1 + CD2
    d_buy_cd1 = (today_d - dt.timedelta(days=133)).isoformat()  # 2026-08-19 equivalent: BUY 450k 46661FJ34 @ 100
    d_pre_cd1 = (today_d - dt.timedelta(days=134)).isoformat()  # 2026-08-18 equivalent: true=$528,785.48
    d_split = (today_d - dt.timedelta(days=184)).isoformat()    # 2026-06-29 equivalent: 1:10 reverse split
    d_pre_sp = (today_d - dt.timedelta(days=185)).isoformat()   # 2026-06-28 equivalent: pre-split
    d_buy_sp = (today_d - dt.timedelta(days=191)).isoformat()   # 2026-06-22 equivalent: BUY 100k XYZ @ $2.50
    d_jan1 = (today_d - dt.timedelta(days=363)).isoformat()     # 2026-01-01 equivalent: true=$200k before deposit

    # Compute exact SnapTrade raw corrupted balances for each date:
    # - CD2 (69355NPP4): pos=5,000 @ 99.9428, tx=+500,000 @ 100.00 -> excess = -0.99 * 500,000 * 100 = -$49,500,000 on d < d_buy_cd2
    cd2_short = -49_500_000.0
    # - CD1 (46661FJ34): BUY +450,000 @ 100.00 on d_buy_cd1, SELL -450,000 @ 96.47 on d_sell_cd1
    span_cd1 = (dt.date.fromisoformat(d_sell_cd1) - dt.date.fromisoformat(d_buy_cd1)).days
    frac_mid = (dt.date.fromisoformat(d_mid_cd1) - dt.date.fromisoformat(d_buy_cd1)).days / span_cd1
    px_mid_cd1 = 100.0 + (96.47 - 100.0) * frac_mid
    cd1_ex_buy = 450_000.0 * (100.0 - 1.0)
    cd1_ex_mid = 450_000.0 * (px_mid_cd1 - px_mid_cd1 / 100.0)

    class _FakeTripleCollisionClient:
      def list_authorizations(self, _u, _s):
        return [{"id": "auth-schwab", "brokerage": {"display_name": "Charles Schwab"}}]

      def list_accounts(self, _u, _s):
        return [{
            "id": "st-401k",
            "brokerage_authorization": "auth-schwab",
            "institution_name": "Charles Schwab",
            "name": "401K",
            "number": "8CD81D92",
            "type": "401(k)",
            "status": "open",
        }]

      def get_account_balances(self, _aid, _u, _s):
        return {"cash": 939.92, "net_value": 615650.22}

      def get_account_positions(self, _aid, _u, _s):
        return [
            {
                "symbol": {"symbol": {"symbol": "69355NPP4", "description": "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US", "type": {"code": "other"}}},
                "units": 5000.0,
                "price": 99.9428,
                "average_purchase_price": 1.0,
                "cash_equivalent": False,
            },
            {
                "symbol": {"symbol": {"symbol": "TSLZ", "description": "T-REX 2X Inverse Tesla ETF", "type": {"code": "etf"}}},
                "units": 10000.0,
                "price": 11.49963,
                "average_purchase_price": 11.50,
                "cash_equivalent": False,
            },
        ]

      def get_account_transactions(self, _aid, _u, _s, **_kw):
        return [
            {"id": "x0", "trade_date": d_buy_sp, "type": "BUY", "symbol": {"symbol": "XYZ"}, "description": "TEST 2X ETF", "units": 100000.0, "price": 2.50, "amount": -250000.0},
            {"id": "x1", "trade_date": d_split, "type": "SPLIT", "symbol": {"symbol": "XYZ"}, "description": "TEST 2X ETF", "units": 10000.0, "price": 0.0, "amount": 0.0},
            {"id": "x2", "trade_date": d_split, "type": "SPLIT", "symbol": {"symbol": "53656TEST"}, "description": "TEST 2X ETF REVERSE SPLIT", "units": -100000.0, "price": 0.0, "amount": 0.0},
            {"id": "x3", "trade_date": d_pre_cd1, "type": "SELL", "symbol": {"symbol": "XYZ"}, "description": "TEST 2X ETF", "units": -10000.0, "price": 28.00, "amount": 280000.0},
            {"id": "x4", "trade_date": d_buy_cd1, "type": "BUY", "symbol": {"symbol": "46661FJ34"}, "description": "JPMORGAN CHASE BK 4.7%31CD FDIC INS", "units": 450000.0, "price": 100.00, "amount": -450000.0},
            {"id": "x5", "trade_date": d_sell_cd1, "type": "SELL", "symbol": {"symbol": "46661FJ34"}, "description": "JPMORGAN CHASE BK 4.7%31CD FDIC INS", "units": -450000.0, "price": 96.47, "amount": 441227.02},
            {"id": "x6", "trade_date": d_buy_cd2, "type": "BUY", "symbol": {"symbol": "69355NPP4"}, "description": "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US", "units": 250000.0, "price": 100.00, "amount": -250000.0},
            {"id": "x7", "trade_date": d_buy_cd2, "type": "BUY", "symbol": {"symbol": "69355NPP4"}, "description": "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US", "units": 250000.0, "price": 100.00, "amount": -250000.0},
            {"id": "x8", "trade_date": d_buy_cd2, "type": "BUY", "symbol": {"symbol": "TSLZ"}, "description": "T-REX 2X Inverse Tesla ETF", "units": 10000.0, "price": 11.50, "amount": -115000.0},
        ]

      def get_account_orders(self, _aid, _u, _s, **_kw):
        return []

      def get_account_balance_history(self, _aid, _u, _s, **_kw):
        return [
            {"date": d_jan1, "total_value": f"{500000.0 - 2500000.0 + cd2_short:.2f}"},
            {"date": d_pre_sp, "total_value": f"{500000.0 - 2500000.0 + cd2_short:.2f}"},
            {"date": d_split, "total_value": f"{500000.0 + cd2_short:.2f}"},
            {"date": d_pre_cd1, "total_value": f"{528785.48 + cd2_short:.2f}"},
            {"date": d_buy_cd1, "total_value": f"{538653.56 + cd2_short + cd1_ex_buy:.2f}"},
            {"date": d_mid_cd1, "total_value": f"{533145.91 + cd2_short + cd1_ex_mid:.2f}"},
            {"date": d_pre_cd2, "total_value": f"{596372.07 + cd2_short:.2f}"},
            {"date": d_buy_cd2, "total_value": "617625.16"},
        ]

    parsed = fetch_and_normalize_snaptrade(_FakeTripleCollisionClient(), enrich_quotes=False)
    bh_map = {pt["date"]: pt["balance"] for pt in parsed["balanceHistory"]}
    # ZERO negative balances across the ENTIRE Net Worth curve!
    self.assertTrue(all(v > 0.0 for v in bh_map.values()), bh_map)
    self.assertAlmostEqual(bh_map[d_pre_cd2], 596372.07, places=2)
    self.assertAlmostEqual(bh_map[d_mid_cd1], 533145.91, places=2)
    self.assertAlmostEqual(bh_map[d_buy_cd1], 538653.56, places=2)
    self.assertAlmostEqual(bh_map[d_pre_cd1], 528785.48, places=2)
    self.assertAlmostEqual(bh_map[d_split], 500000.0, places=2)
    self.assertGreater(bh_map[d_jan1], 450000.0)
    self.assertLess(bh_map[d_jan1], 650000.0)
    self.assertGreater(bh_map[d_pre_sp], 450000.0)
    self.assertLess(bh_map[d_pre_sp], 650000.0)
    # Check max single-day jump stays reasonable (never multi-million corruption!)
    sorted_vals = [bh_map[d] for d in sorted(bh_map.keys())]
    for i in range(1, len(sorted_vals)):
      self.assertLess(abs(sorted_vals[i] - sorted_vals[i - 1]), 150000.0, bh_map)

    # --- Case 2: Offline self-heal of an already-corrupted v3 vault (reproducing exact Dec 30 incident) ---
    corrupted = empty_vault()
    corrupted["accounts"] = json.loads(json.dumps(parsed["accounts"]))
    aid_k = next(iter(corrupted["accounts"].keys()))
    corrupted["positions"] = json.loads(json.dumps(parsed["positions"]))
    corrupted["transactions"] = json.loads(json.dumps(parsed["transactions"]))
    corrupted["balanceHistory"] = [
        {"date": d_jan1, "accountId": aid_k, "balance": -49000000.0, "source": "snaptrade_api", "splitAdjusted": True, "splitRepairVersion": 3},
        {"date": d_pre_sp, "accountId": aid_k, "balance": -49000000.0, "source": "snaptrade_api", "splitAdjusted": True, "splitRepairVersion": 3},
        {"date": d_split, "accountId": aid_k, "balance": 500000.0 + cd2_short, "source": "snaptrade_api"},
        {"date": d_pre_cd1, "accountId": aid_k, "balance": 528785.48 + cd2_short, "source": "snaptrade_api"},
        {"date": d_buy_cd1, "accountId": aid_k, "balance": 538653.56 + cd2_short + cd1_ex_buy, "source": "snaptrade_api"},
        {"date": d_mid_cd1, "accountId": aid_k, "balance": 533145.91 + cd2_short + cd1_ex_mid, "source": "snaptrade_api"},
        {"date": d_sell_cd1, "accountId": aid_k, "balance": 538695.03, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": d_pre_cd2, "accountId": aid_k, "balance": 596372.07 + cd2_short, "source": "snaptrade_api"},
        {"date": d_buy_cd2, "accountId": aid_k, "balance": 617625.16, "cash": 499714.0, "invested": 117911.16, "source": "snaptrade_api"},
        {"date": d_today, "accountId": aid_k, "balance": 615650.22, "cash": 500653.92, "invested": 114996.30, "source": "snaptrade_api"},
    ]
    rep_c1 = repair_snaptrade_vault_anomalies(corrupted)
    self.assertGreaterEqual(rep_c1["balancePointsFixed"], 7)
    c_map = {pt["date"]: pt["balance"] for pt in corrupted["balanceHistory"]}
    self.assertTrue(all(v > 0.0 for v in c_map.values()), c_map)
    self.assertAlmostEqual(c_map[d_pre_cd2], 596372.07, places=2)
    self.assertAlmostEqual(c_map[d_buy_cd1], 538653.56, places=2)
    self.assertAlmostEqual(c_map[d_mid_cd1], 533145.91, places=2)
    self.assertGreater(c_map[d_jan1], 450000.0)
    self.assertEqual(repair_snaptrade_vault_anomalies(corrupted)["balancePointsFixed"], 0)

    # --- Case 3: Unsettled intraday CD sell phantom short (CD gone from /positions, BUY still in /txs) ---
    v_intraday_sell = empty_vault()
    v_intraday_sell["accounts"]["A_CD"] = {
        "id": "A_CD", "name": "IRA", "institution": "Charles Schwab", "type": "Traditional IRA",
        "taxBucket": "tax_deferred", "currentValue": 600000.0, "cashValue": 600000.0, "asOf": d_today,
    }
    v_intraday_sell["positions"] = [
        {"accountId": "A_CD", "symbol": "CASH", "quantity": 600000.0, "lastPrice": 1.0, "currentValue": 600000.0, "isCoreCash": True, "asOf": d_today},
    ]
    v_intraday_sell["transactions"] = [
        {"id": "cd_b1", "date": d_buy_cd2, "accountId": "A_CD", "action": "BUY: CD", "category": "trade_buy",
         "isSweep": False, "symbol": "69355NPP4", "quantity": 500000.0, "price": 1.0, "parQuoted": True,
         "amount": -500000.0, "accountTypeFlag": "SnapTrade"},
    ]
    v_intraday_sell["balanceHistory"] = [
        {"date": d_pre_cd2, "accountId": "A_CD", "balance": 600000.0 - 50_000_000.0, "source": "snaptrade_api"},
        {"date": d_today, "accountId": "A_CD", "balance": 600000.0, "cash": 600000.0, "invested": 0.0, "source": "snaptrade_api"},
    ]
    rep_is = repair_snaptrade_vault_anomalies(v_intraday_sell)
    self.assertEqual(rep_is["balancePointsFixed"], 1)
    is_map = {pt["date"]: pt["balance"] for pt in v_intraday_sell["balanceHistory"]}
    self.assertAlmostEqual(is_map[d_pre_cd2], 600000.0, places=2)
    self.assertEqual(repair_snaptrade_vault_anomalies(v_intraday_sell)["balancePointsFixed"], 0)

    # --- Case 4: Partial sell of a pos_par100 CD (both +$19.8M spike AND -$29.7M cliff on non-split account) ---
    d_p_buy = (today_d - dt.timedelta(days=20)).isoformat()
    d_p_mid = (today_d - dt.timedelta(days=10)).isoformat()
    d_p_sell = (today_d - dt.timedelta(days=5)).isoformat()
    d_p_pre = (today_d - dt.timedelta(days=25)).isoformat()
    v_part = empty_vault()
    v_part["accounts"]["A_PART"] = {
        "id": "A_PART", "name": "Individual", "institution": "Charles Schwab", "type": "Individual Brokerage",
        "taxBucket": "taxable", "currentValue": 500000.0, "cashValue": 500000.0, "asOf": d_today,
    }
    v_part["positions"] = [
        {"accountId": "A_PART", "symbol": "69355NPP4", "description": "PNC BANK 4.8%27CD",
         "quantity": 3000.0, "lastPrice": 100.0, "currentValue": 300000.0, "isCoreCash": False, "asOf": d_today},
    ]
    v_part["transactions"] = [
        {"id": "pb1", "date": d_p_buy, "accountId": "A_PART", "action": "BUY: CD", "category": "trade_buy",
         "isSweep": False, "symbol": "69355NPP4", "quantity": 500000.0, "price": 1.0, "parQuoted": True,
         "amount": -500000.0, "accountTypeFlag": "SnapTrade"},
        {"id": "ps1", "date": d_p_sell, "accountId": "A_PART", "action": "SELL: CD", "category": "trade_sell",
         "isSweep": False, "symbol": "69355NPP4", "quantity": -200000.0, "price": 1.0, "parQuoted": True,
         "amount": 200000.0, "accountTypeFlag": "SnapTrade"},
    ]
    # Before d_p_buy: tx_qty_after=+300k -> excess = -0.99*300k*100 = -$29,700,000
    # Between d_p_buy and d_p_sell: tx_qty_after=-200k -> excess = +0.99*200k*100 = +$19,800,000
    v_part["balanceHistory"] = [
        {"date": d_p_pre, "accountId": "A_PART", "balance": 500000.0 - 29_700_000.0, "source": "snaptrade_api"},
        {"date": d_p_mid, "accountId": "A_PART", "balance": 500000.0 + 19_800_000.0, "source": "snaptrade_api"},
        {"date": d_p_sell, "accountId": "A_PART", "balance": 500000.0, "source": "snaptrade_api"},
        {"date": d_today, "accountId": "A_PART", "balance": 500000.0, "cash": 500000.0, "invested": 0.0, "source": "snaptrade_api"},
    ]
    rep_p = repair_snaptrade_vault_anomalies(v_part)
    self.assertEqual(rep_p["balancePointsFixed"], 2)
    p_map = {pt["date"]: pt["balance"] for pt in v_part["balanceHistory"]}
    self.assertAlmostEqual(p_map[d_p_pre], 500000.0, places=2)
    self.assertAlmostEqual(p_map[d_p_mid], 500000.0, places=2)
    self.assertEqual(repair_snaptrade_vault_anomalies(v_part)["balancePointsFixed"], 0)

    # --- Case 5: merge_parsed_into_vault blocks raw -$49M / +$45M corruption from overwriting clean points ---
    clean_v = empty_vault()
    clean_v["accounts"]["A_CLEAN"] = {
        "id": "A_CLEAN", "name": "401K", "institution": "Charles Schwab", "type": "401(k)",
        "taxBucket": "tax_deferred", "currentValue": 600000.0, "asOf": d_today,
    }
    clean_v["balanceHistory"] = [
        {"date": d_pre_cd2, "accountId": "A_CLEAN", "balance": 596372.07, "source": "snaptrade_api"},
        {"date": d_buy_cd1, "accountId": "A_CLEAN", "balance": 538653.56, "source": "snaptrade_api", "parAdjusted": True},
    ]
    bad_sync = {
        "kind": "snaptrade_api",
        "filename": "bad_sync",
        "asOf": d_today,
        "accounts": clean_v["accounts"],
        "positions": [],
        "balanceHistory": [
            {"date": d_pre_cd2, "accountId": "A_CLEAN", "balance": -48903627.93, "source": "snaptrade_api"},
            {"date": d_buy_cd1, "accountId": "A_CLEAN", "balance": 45088653.56, "source": "snaptrade_api"},
        ],
    }
    merge_parsed_into_vault(clean_v, bad_sync)
    cm = {pt["date"]: pt["balance"] for pt in clean_v["balanceHistory"]}
    self.assertAlmostEqual(cm[d_pre_cd2], 596372.07, places=2)
    self.assertAlmostEqual(cm[d_buy_cd1], 538653.56, places=2)

  def test_53_gdrive_aead_encryption_tamper_wrong_passphrase(self) -> None:
    from py.gdrive_sync import (
        GDriveCryptoError,
        decrypt_sync_payload,
        encrypt_sync_payload,
    )

    payload = {
        "format": "mynetworth_cloud_sync_v1",
        "vault": {
            "accounts": {"A1": {"id": "A1", "name": "Jing Roth IRA 账户", "currentValue": 425123.45}},
            "settings": {"language": "zh", "spendingCategoryOverrides": {"tx_1": "Dining"}},
        },
    }
    blob1 = encrypt_sync_payload(payload, "correct-horse-battery-staple", kdf_iterations=10_000)
    blob2 = encrypt_sync_payload(payload, "correct-horse-battery-staple", kdf_iterations=10_000)

    # Random salt & nonce guarantee semantic security (different ciphertexts for identical input)
    self.assertNotEqual(blob1, blob2)
    self.assertTrue(blob1.startswith(b"MNWENC1\x01"))
    self.assertNotIn(b"Jing Roth IRA", blob1)
    self.assertNotIn(b"425123.45", blob1)

    decoded = decrypt_sync_payload(blob1, "correct-horse-battery-staple")
    self.assertEqual(decoded, payload)

    # Wrong passphrase fails MAC verification cleanly
    with self.assertRaises(GDriveCryptoError):
      decrypt_sync_payload(blob1, "wrong-passphrase")

    # Tampering with header, ciphertext, or MAC tag is rejected before decryption
    for flip_idx in (12, len(blob1) // 2, len(blob1) - 1):
      tampered = bytearray(blob1)
      tampered[flip_idx] ^= 0x01
      with self.assertRaises(GDriveCryptoError):
        decrypt_sync_payload(bytes(tampered), "correct-horse-battery-staple")

    # Truncated / bogus data rejected
    with self.assertRaises(GDriveCryptoError):
      decrypt_sync_payload(b"MNWENC1\x01short", "correct-horse-battery-staple")
    with self.assertRaises(GDriveCryptoError):
      decrypt_sync_payload(b"NOTVALID" + b"\x00" * 100, "correct-horse-battery-staple")

  def test_54_gdrive_multi_device_conflict_free_merge(self) -> None:
    from py.gdrive_sync import (
        merge_vaults_for_sync,
        record_fixed_asset_deletion,
        record_settings_mutation,
    )

    # Shared baseline on both Desktop & Android
    base = empty_vault()
    base["updatedAt"] = "2026-12-29T12:00:00Z"
    base["accounts"]["FID_ROTH"] = {
        "id": "FID_ROTH", "name": "Roth IRA", "institution": "Fidelity", "type": "Roth IRA",
        "taxBucket": "tax_free", "maskedNumber": "****1111", "currentValue": 100000.0,
        "cashValue": 10000.0, "investedValue": 90000.0, "asOf": "2026-12-29",
        "brokerSyncedAt": "2026-12-29T21:00:00Z", "snapTradeId": "st_fid_1",
    }
    base["accounts"]["BOA_ST"] = {
        "id": "BOA_ST", "name": "Adv Plus Banking - 5753", "institution": "Bank of America",
        "type": "Checking", "taxBucket": "cash", "maskedNumber": "****5753",
        "currentValue": 12000.0, "cashValue": 12000.0, "asOf": "2026-12-29",
        "snapTradeId": "st_boa_1",
    }
    base["positions"] = [
        {"accountId": "FID_ROTH", "symbol": "ETHT", "quantity": 100.0, "lastPrice": 5.55,
         "currentValue": 555.0, "isCoreCash": False, "asOf": "2026-12-29"},
    ]
    base["transactions"] = [
        {"id": "tx_shared", "date": "2026-12-28", "accountId": "BOA_ST", "description": "DELTA AIR",
         "amount": -420.0, "category": "shopping"},
    ]
    base["fixedAssets"] = [
        {"id": "FA_HOME", "kind": "house", "name": "Primary Home", "estimatedValue": 900000.0,
         "loanBalance": 300000.0, "asOf": "2026-12-28", "updatedAt": "2026-12-28T10:00:00Z"},
        {"id": "FA_OLD", "kind": "car", "name": "Sold Sedan", "estimatedValue": 15000.0,
         "loanBalance": 0.0, "asOf": "2026-12-28", "updatedAt": "2026-12-28T10:00:00Z"},
    ]
    base["aiTradingReports"] = [
        {"id": "rep_1", "createdAt": "2026-12-28T15:00:00Z", "language": "en",
         "markdown": "# Report EN", "translations": {"en": "# Report EN"}},
    ]

    # --- Desktop edits ---
    desktop = json.loads(json.dumps(base))
    desktop["updatedAt"] = "2026-12-30T16:00:00Z"
    # Fidelity intraday CSV upload on Desktop
    desktop["accounts"]["FID_ROTH"]["csvOverrideAt"] = "2026-12-30T15:30:00Z"
    desktop["accounts"]["FID_ROTH"]["currentValue"] = 108000.0
    desktop["accounts"]["FID_ROTH"]["asOf"] = "2026-12-30"
    desktop["positions"] = [
        {"accountId": "FID_ROTH", "symbol": "ETHD", "quantity": 200.0, "lastPrice": 12.0,
         "currentValue": 2400.0, "isCoreCash": False, "asOf": "2026-12-30", "dayGainSource": "broker"},
    ]
    desktop["accounts"]["SCHWAB_1"] = {
        "id": "SCHWAB_1", "name": "Schwab Brokerage", "institution": "Charles Schwab",
        "type": "Individual", "taxBucket": "taxable", "maskedNumber": "****9999",
        "currentValue": 50000.0, "asOf": "2026-12-30",
    }
    desktop["fixedAssets"][0]["estimatedValue"] = 950000.0
    desktop["fixedAssets"][0]["updatedAt"] = "2026-12-30T15:40:00Z"
    desktop["aiTradingReports"][0]["translations"]["zh"] = "# 中文报告"
    desktop["balanceHistory"] = [
        {"date": "2026-12-30", "accountId": "FID_ROTH", "balance": 108000.0, "source": "positions_csv"},
    ]
    old_ds = json.loads(json.dumps(desktop["settings"]))
    desktop["settings"]["spendingCategoryOverrides"] = {"tx_desktop": "Travel"}
    desktop["settings"]["spendingCategoryRules"] = [
        {"pattern": "delta air", "category": "Travel", "updatedAt": "2026-12-30T15:00:00Z"}
    ]
    desktop["settings"]["holdingClassOverrides"] = {"ETHD": "Crypto"}
    desktop["settings"]["watchDownloads"] = True
    desktop["settings"]["watchDirs"] = ["/home/user/Exports"]
    record_settings_mutation(desktop, old_ds, desktop["settings"], now_iso="2026-12-30T15:00:00Z")

    # --- Android concurrent edits (different changes on phone!) ---
    android = json.loads(json.dumps(base))
    android["updatedAt"] = "2026-12-30T16:05:00Z"
    # Android synced older Akoya Fidelity data (must NOT clobber Desktop's intraday CSV!)
    android["accounts"]["FID_ROTH"]["brokerSyncedAt"] = "2026-12-30T10:00:00Z"
    android["accounts"]["FID_ROTH"]["asOf"] = "2026-12-30"
    android["accounts"]["FID_ROTH"]["currentValue"] = 100500.0
    # Android linked same BoA 5753 via Plaid (must deduplicate cleanly with BOA_ST!)
    android["accounts"]["BOA_PLAID"] = {
        "id": "BOA_PLAID", "name": "Adv Plus Banking", "institution": "Bank of America",
        "type": "Checking", "taxBucket": "cash", "maskedNumber": "****5753",
        "currentValue": 12250.0, "cashValue": 12250.0, "asOf": "2026-12-30",
        "plaidAccountId": "pl_boa_5753", "plaidItemId": "item_boa",
    }
    android["transactions"].append({
        "id": "tx_android_plaid", "date": "2026-12-30", "accountId": "BOA_PLAID",
        "description": "BLUE BOTTLE COFFEE", "amount": -7.50, "category": "dining",
    })
    android["balanceHistory"] = [
        {"date": "2026-12-30", "accountId": "FID_ROTH", "balance": 100500.0, "source": "snaptrade_api"},
        {"date": "2026-12-30", "accountId": "BOA_PLAID", "balance": 12250.0, "cash": 12250.0, "source": "plaid_api"},
    ]
    # Android deleted FA_OLD
    android["fixedAssets"] = [a for a in android["fixedAssets"] if a["id"] != "FA_OLD"]
    record_fixed_asset_deletion(android, "FA_OLD", now_iso="2026-12-30T16:01:00Z")
    old_as = json.loads(json.dumps(android["settings"]))
    android["settings"]["spendingCategoryOverrides"] = {"tx_android": "Dining"}
    android["settings"]["spendingCategoryRules"] = [
        {"pattern": "blue bottle", "category": "Dining", "updatedAt": "2026-12-30T16:02:00Z"}
    ]
    android["settings"]["holdingClassOverrides"] = {"69355NPP4": "Cash & Core"}
    android["settings"]["nwPeriodMode"] = "YTD"
    android["settings"]["watchDownloads"] = False
    android["settings"]["watchDirs"] = []
    record_settings_mutation(android, old_as, android["settings"], now_iso="2026-12-30T16:02:00Z")

    merged, summary = merge_vaults_for_sync(desktop, android, device_id="dev_desktop")
    self.assertTrue(summary["localChanged"])
    self.assertTrue(summary["remoteChanged"])

    # 1. Both Desktop & Android spending/holding overrides & rules survived!
    self.assertEqual(merged["settings"]["spendingCategoryOverrides"]["tx_desktop"], "Travel")
    self.assertEqual(merged["settings"]["spendingCategoryOverrides"]["tx_android"], "Dining")
    rule_pats = {r["pattern"]: r["category"] for r in merged["settings"]["spendingCategoryRules"]}
    self.assertEqual(rule_pats["delta air"], "Travel")
    self.assertEqual(rule_pats["blue bottle"], "Dining")
    self.assertEqual(merged["settings"]["holdingClassOverrides"]["ETHD"], "Crypto")
    self.assertEqual(merged["settings"]["holdingClassOverrides"]["69355NPP4"], "Cash & Core")
    self.assertEqual(merged["settings"]["nwPeriodMode"], "YTD")
    # Desktop local-only watcher paths preserved
    self.assertTrue(merged["settings"]["watchDownloads"])
    self.assertEqual(merged["settings"]["watchDirs"], ["/home/user/Exports"])

    # 2. Desktop Fidelity CSV override preserved over stale Android Akoya data!
    self.assertEqual(merged["accounts"]["FID_ROTH"]["currentValue"], 108000.0)
    fid_syms = [p["symbol"] for p in merged["positions"] if p["accountId"] == "FID_ROTH"]
    self.assertEqual(fid_syms, ["ETHD"])
    bh_fid = [pt for pt in merged["balanceHistory"] if pt["accountId"] == "FID_ROTH" and pt["date"] == "2026-12-30"]
    self.assertEqual(bh_fid[0]["balance"], 108000.0)

    # 3. Cross-provider BoA accounts (SnapTrade + Plaid last-4 5753) deduplicated into ONE account!
    boa_accts = [a for a in merged["accounts"].values() if a.get("institution") == "Bank of America"]
    self.assertEqual(len(boa_accts), 1)
    self.assertIn("SCHWAB_1", merged["accounts"])

    # 4. Transactions unioned (both shared + android plaid tx present)
    tx_ids = {t["id"] for t in merged["transactions"]}
    self.assertIn("tx_shared", tx_ids)
    self.assertIn("tx_android_plaid", tx_ids)

    # 5. Fixed assets: Desktop's updated home valuation kept AND Android's FA_OLD deletion respected!
    fa_by_id = {a["id"]: a for a in merged["fixedAssets"]}
    self.assertIn("FA_HOME", fa_by_id)
    self.assertEqual(fa_by_id["FA_HOME"]["estimatedValue"], 950000.0)
    self.assertNotIn("FA_OLD", fa_by_id)

    # 6. AI report translations merged cleanly
    self.assertEqual(merged["aiTradingReports"][0]["translations"]["zh"], "# 中文报告")
    self.assertEqual(merged["aiTradingReports"][0]["translations"]["en"], "# Report EN")

    # 7. Idempotency: merging merged with itself reports zero changes
    _, idem_sum = merge_vaults_for_sync(merged, merged, device_id="dev_desktop")
    self.assertFalse(idem_sum["localChanged"])
    self.assertFalse(idem_sum["remoteChanged"])

    # 8. Fresh demo device pulling real vault adopts real vault cleanly
    demo_v = empty_vault()
    demo_v["isDemo"] = True
    demo_v["accounts"]["DEMO_1"] = {"id": "DEMO_1", "name": "Demo Account", "currentValue": 1.0}
    adopted, adopt_sum = merge_vaults_for_sync(demo_v, merged, device_id="dev_fresh")
    self.assertEqual(adopt_sum["mode"], "adopted_remote")
    self.assertFalse(adopted["isDemo"])
    self.assertNotIn("DEMO_1", adopted["accounts"])
    self.assertIn("FID_ROTH", adopted["accounts"])

  def test_55_gdrive_cas_conflict_retry_and_encrypted_configs(self) -> None:
    import hashlib
    from py.gdrive_sync import GDriveSyncManager, GoogleDriveClient
    from py.server import VaultStore

    # Build a realistic in-memory Google Drive v3 API mock supporting CAS revision tracking
    cloud_state: dict[str, object] = {"files": {}, "seq": 0, "inject_race_once": False, "race_payload": None}

    def _mock_http(method: str, url: str, *, headers=None, body=None, timeout=30.0):
      parsed = urlparse(url)
      path = parsed.path
      qs = parse_qs(parsed.query)
      if path.endswith("/token"):
        form = parse_qs((body or b"").decode("utf-8"))
        gt = (form.get("grant_type") or [""])[0]
        if gt == "authorization_code":
          return (200, {}, json.dumps({
              "access_token": "tok_initial",
              "refresh_token": "rtok_secret_123",
              "expires_in": 3600,
          }).encode("utf-8"))
        return (200, {}, json.dumps({"access_token": "tok_refreshed", "expires_in": 3600}).encode("utf-8"))

      if path.endswith("/about"):
        return (200, {}, json.dumps({"user": {"emailAddress": "syncuser@gmail.com", "displayName": "Sync User"}}).encode("utf-8"))

      if method == "GET" and path.endswith("/files"):
        flist = [
            {k: v for k, v in f.items() if k != "bytes"}
            for f in cloud_state["files"].values()  # type: ignore[union-attr]
        ]
        return (200, {}, json.dumps({"files": flist}).encode("utf-8"))

      if method == "POST" and "/upload/" in path and path.endswith("/files"):
        # Extract binary payload from multipart body
        raw_b = body or b""
        marker = b"Content-Type: application/octet-stream\r\n\r\n"
        idx = raw_b.index(marker) + len(marker)
        end_idx = raw_b.rindex(b"\r\n--")
        content = raw_b[idx:end_idx]
        cloud_state["seq"] = int(cloud_state["seq"]) + 1  # type: ignore[arg-type]
        fid = f"gd_file_{cloud_state['seq']}"
        meta = {
            "id": fid,
            "name": "mynetworth_vault.enc",
            "modifiedTime": "2026-12-30T17:00:00Z",
            "size": str(len(content)),
            "version": str(cloud_state["seq"]),
            "headRevisionId": f"rev_{cloud_state['seq']}",
            "md5Checksum": hashlib.md5(content).hexdigest(),
            "bytes": content,
        }
        cloud_state["files"][fid] = meta  # type: ignore[index]
        return (200, {}, json.dumps({k: v for k, v in meta.items() if k != "bytes"}).encode("utf-8"))

      if "/files/" in path:
        fid = path.rsplit("/files/", 1)[1]
        fobj = cloud_state["files"].get(fid)  # type: ignore[union-attr]
        if not fobj:
          return (404, {}, b'{"error":{"message":"Not found"}}')
        if method == "GET" and (qs.get("alt") or [""])[0] == "media":
          return (200, {}, fobj["bytes"])
        if method == "GET":
          # Simulate concurrent upload from another device right before CAS check!
          if cloud_state["inject_race_once"] and cloud_state["race_payload"] is not None:
            cloud_state["inject_race_once"] = False
            cloud_state["seq"] = int(cloud_state["seq"]) + 1  # type: ignore[arg-type]
            race_b = cloud_state["race_payload"]
            fobj["bytes"] = race_b
            fobj["size"] = str(len(race_b))
            fobj["version"] = str(cloud_state["seq"])
            fobj["headRevisionId"] = f"rev_{cloud_state['seq']}"
            fobj["md5Checksum"] = hashlib.md5(race_b).hexdigest()
          return (200, {}, json.dumps({k: v for k, v in fobj.items() if k != "bytes"}).encode("utf-8"))
        if method == "PATCH":
          content = body or b""
          cloud_state["seq"] = int(cloud_state["seq"]) + 1  # type: ignore[arg-type]
          fobj["bytes"] = content
          fobj["size"] = str(len(content))
          fobj["version"] = str(cloud_state["seq"])
          fobj["headRevisionId"] = f"rev_{cloud_state['seq']}"
          fobj["md5Checksum"] = hashlib.md5(content).hexdigest()
          return (200, {}, json.dumps({k: v for k, v in fobj.items() if k != "bytes"}).encode("utf-8"))
        if method == "DELETE":
          cloud_state["files"].pop(fid, None)  # type: ignore[union-attr]
          return (204, {}, b"")

      return (404, {}, b"{}")

    class _DummyCfgMgr:
      def __init__(self, initial=None):
        self.cfg = initial
      def export_raw_config(self):
        return json.loads(json.dumps(self.cfg)) if self.cfg else None
      def import_raw_config(self, raw):
        self.cfg = json.loads(json.dumps(raw))

    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      # Device A (Desktop)
      store_a = VaultStore(p / "desktop" / "vault.json")
      store_a.replace_or_update({
          "replaceFull": True,
          "vault": {
              **empty_vault(),
              "accounts": {"A_FID": {"id": "A_FID", "name": "Fidelity", "institution": "Fidelity", "type": "Roth IRA", "taxBucket": "tax_free", "currentValue": 200000.0, "asOf": "2026-12-30"}},
              "settings": {**empty_vault()["settings"], "spendingCategoryOverrides": {"tx_a": "Travel"}},
          },
      })
      st_a = _DummyCfgMgr({"clientId": "st_cid", "consumerKey": "st_key", "updatedAt": "2026-12-30T10:00:00Z"})
      pl_a = _DummyCfgMgr({"clientId": "pl_cid", "secret": "pl_sec", "items": [{"itemId": "it_boa", "lastSyncAt": "2026-12-30T10:00:00Z"}], "updatedAt": "2026-12-30T10:00:00Z"})
      gd_client = GoogleDriveClient(http_requester=_mock_http)
      mgr_a = GDriveSyncManager(
          config_path=p / "desktop" / "gdrive_sync_config.json",
          vault_store=store_a,
          backup_dir=p / "desktop" / "backups",
          client=gd_client,
          config_providers={"snaptrade": st_a, "plaid": pl_a},
          kdf_iterations=10_000,
      )
      mgr_a.configure(client_id="cid_test", client_secret="csec_top_secret", passphrase="my-secret-passphrase", sync_configs=True)
      oauth_res = mgr_a.start_oauth(redirect_uri="http://127.0.0.1:8780/api/gdrive/oauth/callback")
      self.assertIn("code_challenge_method=S256", oauth_res["authUrl"])
      self.assertIn("drive.appdata", oauth_res["authUrl"])
      mgr_a.complete_oauth_callback(code="auth_code_1", state=oauth_res["state"])

      # Verify 0600 permissions & secret redaction in public_status
      mode = (p / "desktop" / "gdrive_sync_config.json").stat().st_mode & 0o777
      self.assertEqual(mode, 0o600)
      pub = mgr_a.public_status()
      pub_str = json.dumps(pub)
      self.assertNotIn("csec_top_secret", pub_str)
      self.assertNotIn("rtok_secret_123", pub_str)
      self.assertNotIn("my-secret-passphrase", pub_str)
      self.assertEqual(pub["userEmail"], "syncuser@gmail.com")
      self.assertTrue(pub["ready"])

      # Initial encrypted upload from Desktop
      s1, _ = mgr_a.sync_now()
      self.assertEqual(s1["action"], "initial_upload")
      self.assertEqual(len(cloud_state["files"]), 1)  # type: ignore[arg-type]

      # Device B (Android) connects with same passphrase -> pulls vault AND encrypted API configs!
      store_b = VaultStore(p / "android" / "vault.json")
      st_b = _DummyCfgMgr(None)
      pl_b = _DummyCfgMgr(None)
      mgr_b = GDriveSyncManager(
          config_path=p / "android" / "gdrive_sync_config.json",
          vault_store=store_b,
          backup_dir=p / "android" / "backups",
          client=gd_client,
          config_providers={"snaptrade": st_b, "plaid": pl_b},
          kdf_iterations=10_000,
      )
      mgr_b.configure(client_id="cid_test", client_secret="csec_top_secret", passphrase="my-secret-passphrase", sync_configs=True)
      oa_b = mgr_b.start_oauth(redirect_uri="http://127.0.0.1:9999/api/gdrive/oauth/callback")
      mgr_b.complete_oauth_callback(code="auth_code_2", state=oa_b["state"])
      s2, _ = mgr_b.sync_now()
      self.assertEqual(s2["action"], "pulled")
      self.assertIn("A_FID", store_b.snapshot()[1]["accounts"])
      self.assertEqual(st_b.cfg["clientId"], "st_cid")
      self.assertEqual(pl_b.cfg["items"][0]["itemId"], "it_boa")

      # Now simulate simultaneous conflicting edits + CAS race during Desktop's upload!
      # Android edits holdingClassOverrides & pushes a newer cloud version right as Desktop is about to upload
      store_b.replace_or_update({"settings": {"holdingClassOverrides": {"ETHT": "Crypto"}}})
      from py.gdrive_sync import encrypt_sync_payload
      _, v_b_race = store_b.snapshot()
      cloud_state["race_payload"] = encrypt_sync_payload(
          {"format": "mynetworth_cloud_sync_v1", "vault": v_b_race},
          "my-secret-passphrase",
          kdf_iterations=10_000,
      )
      cloud_state["inject_race_once"] = True

      # Desktop edits spendingCategoryOverrides concurrently -> CAS detects race -> retries -> BOTH edits survive!
      store_a.replace_or_update({"settings": {"spendingCategoryOverrides": {"tx_a": "Travel", "tx_desktop_2": "Groceries"}}})
      s3, _ = mgr_a.sync_now()
      self.assertEqual(s3["attempts"], 2)
      _, v_a_final = store_a.snapshot()
      self.assertEqual(v_a_final["settings"]["holdingClassOverrides"]["ETHT"], "Crypto")
      self.assertEqual(v_a_final["settings"]["spendingCategoryOverrides"]["tx_desktop_2"], "Groceries")
      # Pre-merge safety backup created on Desktop!
      baks = list((p / "desktop" / "backups").glob("pre_cloud_sync_*.json"))
      self.assertGreaterEqual(len(baks), 1)
      self.assertEqual(baks[0].stat().st_mode & 0o777, 0o600)

  def test_56_gdrive_http_endpoints_and_oauth_callback(self) -> None:
    import hashlib
    from py.gdrive_sync import GoogleDriveClient

    cloud_files: dict[str, dict[str, object]] = {}

    def _mock_http(method: str, url: str, *, headers=None, body=None, timeout=30.0):
      parsed = urlparse(url)
      path = parsed.path
      if path.endswith("/token"):
        return (200, {}, json.dumps({"access_token": "tok_http", "refresh_token": "rtok_http", "expires_in": 3600}).encode("utf-8"))
      if path.endswith("/about"):
        return (200, {}, json.dumps({"user": {"emailAddress": "http@gmail.com"}}).encode("utf-8"))
      if method == "GET" and path.endswith("/files"):
        return (200, {}, json.dumps({"files": [{k: v for k, v in f.items() if k != "bytes"} for f in cloud_files.values()]}).encode("utf-8"))
      if method == "POST" and "/upload/" in path and path.endswith("/files"):
        raw_b = body or b""
        marker = b"Content-Type: application/octet-stream\r\n\r\n"
        content = raw_b[raw_b.index(marker) + len(marker):raw_b.rindex(b"\r\n--")]
        meta = {"id": "f1", "name": "mynetworth_vault.enc", "size": str(len(content)), "version": "1",
                "headRevisionId": "r1", "md5Checksum": hashlib.md5(content).hexdigest(), "bytes": content}
        cloud_files["f1"] = meta
        return (200, {}, json.dumps({k: v for k, v in meta.items() if k != "bytes"}).encode("utf-8"))
      if "/files/" in path:
        fid = path.rsplit("/files/", 1)[1]
        if method == "DELETE":
          cloud_files.pop(fid, None)
          return (204, {}, b"")
      return (404, {}, b"{}")

    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      srv = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=p / "vault.json", imports_dir=p / "imp", archive_dir=p / "arch",
          snaptrade_config_path=p / "st.json", plaid_config_path=p / "pl.json",
          ai_config_path=p / "ai.json", gdrive_config_path=p / "gd.json",
          gdrive_client=GoogleDriveClient(http_requester=_mock_http),
          gdrive_kdf_iterations=10_000,
          quote_fetcher=None,
          android_mode=True,
      )
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base_url = f"http://127.0.0.1:{srv.server_address[1]}"
      try:
        # 1. Configure Client ID + Secret + Passphrase
        req1 = urllib.request.Request(
            f"{base_url}/api/gdrive/config",
            data=json.dumps({
                "clientId": "cid_http", "clientSecret": "csec_http",
                "passphrase": "pass-http-123", "autoSyncMinutes": 15,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req1, timeout=10) as r1:
          d1 = json.loads(r1.read().decode("utf-8"))
        self.assertTrue(d1["ok"])
        self.assertTrue(d1["gdrive"]["configured"])
        self.assertTrue(d1["gdrive"]["hasPassphrase"])
        self.assertNotIn("csec_http", json.dumps(d1))
        self.assertNotIn("pass-http-123", json.dumps(d1))

        # 2. Start OAuth -> verify redirect_uri points to this loopback port
        req2 = urllib.request.Request(
            f"{base_url}/api/gdrive/oauth/start", data=b"{}",
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req2, timeout=10) as r2:
          d2 = json.loads(r2.read().decode("utf-8"))
        self.assertTrue(d2["ok"])
        auth_qs = parse_qs(urlparse(d2["authUrl"]).query)
        state_val = auth_qs["state"][0]
        self.assertIn(f"127.0.0.1:{srv.server_address[1]}/api/gdrive/oauth/callback", d2["redirectUri"])

        # 3. Simulate Google redirecting back to /api/gdrive/oauth/callback (Android trampoline!)
        cb_url = f"{base_url}/api/gdrive/oauth/callback?code=code_xyz&state={state_val}"
        with urllib.request.urlopen(cb_url, timeout=10) as r3:
          cb_html = r3.read().decode("utf-8")
        self.assertIn("Google Drive Connected", cb_html)
        self.assertIn("mynetworth://open?gdrive=connected", cb_html)

        # Wait briefly for callback's background sync or run sync?wait=1
        time.sleep(0.15)
        req4 = urllib.request.Request(
            f"{base_url}/api/gdrive/sync?wait=1", data=b"{}",
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req4, timeout=10) as r4:
          d4 = json.loads(r4.read().decode("utf-8"))
        self.assertTrue(d4["ok"])
        self.assertTrue(d4["gdrive"]["ready"])
        self.assertEqual(d4["gdrive"]["userEmail"], "http@gmail.com")
        self.assertIn("f1", cloud_files)

        # 4. Full backup export includes gdriveConfig
        req5 = urllib.request.Request(f"{base_url}/api/backup/export", data=b"{}", method="POST")
        with urllib.request.urlopen(req5, timeout=10) as r5:
          d5 = json.loads(r5.read().decode("utf-8"))
        self.assertEqual(d5["backup"]["gdriveConfig"]["clientId"], "cid_http")

        # 5. Disconnect with deleteRemote=True deletes cloud file cleanly
        req6 = urllib.request.Request(
            f"{base_url}/api/gdrive/disconnect",
            data=json.dumps({"deleteRemote": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req6, timeout=10) as r6:
          d6 = json.loads(r6.read().decode("utf-8"))
        self.assertTrue(d6["ok"])
        self.assertFalse(d6["gdrive"]["connected"])
        self.assertEqual(len(cloud_files), 0)
      finally:
        srv.shutdown()
        srv.server_close()

  def test_57_android_snaptrade_only_todays_change_matches_desktop_after_yesterday_trades(self) -> None:
    """Regression: when user traded heavily yesterday on Fidelity/Schwab and uploaded Positions CSV
    only on Desktop (not Android), Android's stale pre-trade yesterday `snaptrade_api` snapshot
    must self-heal after overnight SnapTrade settlement so Today's Change matches Desktop & Holdings,
    while never double-counting Cash & Core CDs (e.g. 69355NPP4) or clobbering overnight interest."""
    from py.market_quotes import enrich_positions_with_quotes
    from py.server import VaultStore

    quotes = {
        "ETHD": {"symbol": "ETHD", "price": 50.10, "prevClose": 51.37, "prevCloseSource": "yahoo_1d", "change": -1.27, "changePct": -2.47, "tradeDate": "2026-12-30"},
        "TSLZ": {"symbol": "TSLZ", "price": 8.15, "prevClose": 8.34, "prevCloseSource": "yahoo_1d", "change": -0.19, "changePct": -2.28, "tradeDate": "2026-12-30"},
    }

    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      # Android vault state from yesterday (2026-12-29) BEFORE overnight Akoya settlement:
      #  - FID_IRA: user sold $1.1M SOXX into cash on Dec 29; Android only saw pre-trade Akoya ($56 cash + $1,230,982 invested)!
      #  - FID_ALLCASH: user sold 100% of shares into $200k cash on Dec 29; Android still saw pre-trade $195k invested!
      #  - FID_401K: unquoted 401k fund; Android saw stale Dec 29 intraday point, today SnapTrade sends settled non-fallback eodSnapshot!
      #  - SCH_401K: already synced post-trade on Dec 29 (holds CD 69355NPP4 in cashValue + ETHD/TSLZ), plus +$939.92 overnight interest!
      android_init = empty_vault()
      android_init["accounts"] = {
          "FID_IRA": {
              "id": "FID_IRA", "snapTradeId": "st_fid_ira", "name": "Trad IRA", "institution": "Fidelity",
              "institutionFreshness": "delayed", "type": "Traditional IRA", "taxBucket": "tax_deferred",
              "currentValue": 1231038.24, "cashValue": 56.03, "investedValue": 1230982.21, "asOf": "2026-12-29",
          },
          "FID_ALLCASH": {
              "id": "FID_ALLCASH", "snapTradeId": "st_fid_cash", "name": "All Cash IRA", "institution": "Fidelity",
              "institutionFreshness": "delayed", "type": "Roth IRA", "taxBucket": "tax_free",
              "currentValue": 195000.0, "cashValue": 0.0, "investedValue": 195000.0, "asOf": "2026-12-29",
          },
          "FID_401K": {
              "id": "FID_401K", "snapTradeId": "st_fid_401k", "name": "Fidelity 401K", "institution": "Fidelity",
              "institutionFreshness": "delayed", "type": "401(k)", "taxBucket": "tax_deferred",
              "currentValue": 530000.0, "cashValue": 0.0, "investedValue": 530000.0, "asOf": "2026-12-29",
          },
          "SCH_401K": {
              "id": "SCH_401K", "snapTradeId": "st_sch_401k", "name": "Schwab 401K", "institution": "Charles Schwab",
              "institutionFreshness": "realtime", "type": "401(k)", "taxBucket": "tax_deferred",
              "currentValue": 617625.16, "cashValue": 499714.0, "investedValue": 117911.16, "asOf": "2026-12-29",
          },
      }
      android_init["balanceHistory"] = [
          {"date": "2026-12-29", "accountId": "FID_IRA", "balance": 1231038.24, "cash": 56.03, "invested": 1230982.21, "source": "snaptrade_api"},
          {"date": "2026-12-29", "accountId": "FID_ALLCASH", "balance": 195000.0, "cash": 0.0, "invested": 195000.0, "source": "snaptrade_api"},
          {"date": "2026-12-29", "accountId": "FID_401K", "balance": 530000.0, "cash": 0.0, "invested": 530000.0, "source": "snaptrade_api"},
          {"date": "2026-12-29", "accountId": "SCH_401K", "balance": 617625.16, "cash": 499714.0, "invested": 117911.16, "source": "snaptrade_api"},
      ]
      v_path = p / "android_vault.json"
      v_path.write_text(json.dumps(android_init), encoding="utf-8")
      store = VaultStore(v_path)

      # Today (2026-12-30) SnapTrade sync arrives AFTER Fidelity overnight settlement!
      # Note: FID_IRA has 1000 ETHD + 8000 TSLZ -> prevClose inv = 1000*51.37 + 8000*8.34 = 51370 + 66720 = 118090.0
      # live inv = 1000*50.10 + 8000*8.15 = 50100 + 65200 = 115300.0 -> true dayGain = -2790.0!
      # SCH_401K has CD 69355NPP4 ($499,714 in Cash & Core!) + $939.92 cash + 1000 ETHD + 7978.5563 TSLZ (prevClose inv = 117911.16)!
      parsed_today = {
          "kind": "snaptrade_api",
          "filename": "SnapTrade Sync (2026-12-30)",
          "asOf": "2026-12-30",
          "accounts": {
              "FID_IRA": {
                  "id": "FID_IRA", "snapTradeId": "st_fid_ira", "name": "Trad IRA", "institution": "Fidelity",
                  "institutionFreshness": "delayed", "type": "Traditional IRA", "taxBucket": "tax_deferred",
                  "positionsSource": "snaptrade_api",
                  "currentValue": 1215300.03, "cashValue": 1100000.03, "investedValue": 115300.0,
                  "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": "2026-12-30",
              },
              "FID_ALLCASH": {
                  "id": "FID_ALLCASH", "snapTradeId": "st_fid_cash", "name": "All Cash IRA", "institution": "Fidelity",
                  "institutionFreshness": "delayed", "type": "Roth IRA", "taxBucket": "tax_free",
                  "positionsSource": "snaptrade_api",
                  "currentValue": 200000.0, "cashValue": 200000.0, "investedValue": 0.0,
                  "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": "2026-12-30",
              },
              "FID_401K": {
                  "id": "FID_401K", "snapTradeId": "st_fid_401k", "name": "Fidelity 401K", "institution": "Fidelity",
                  "institutionFreshness": "delayed", "type": "401(k)", "taxBucket": "tax_deferred",
                  "positionsSource": "snaptrade_api",
                  "currentValue": 536704.74, "cashValue": 0.0, "investedValue": 536704.74,
                  "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": "2026-12-30",
              },
              "SCH_401K": {
                  "id": "SCH_401K", "snapTradeId": "st_sch_401k", "name": "Schwab 401K", "institution": "Charles Schwab",
                  "institutionFreshness": "realtime", "type": "401(k)", "taxBucket": "tax_deferred",
                  "positionsSource": "snaptrade_api",
                  "currentValue": 615779.56, "cashValue": 500653.92, "investedValue": 115125.64,
                  "dayGain": 0.0, "dayGainSource": "balance_history", "asOf": "2026-12-30",
              },
          },
          "positions": [
              {"accountId": "FID_IRA", "symbol": "ETHD", "quantity": 1000.0, "lastPrice": 51.37, "currentValue": 51370.0, "costBasis": 51000.0, "assetClass": "Crypto & Digital", "isCoreCash": False, "asOf": "2026-12-30"},
              {"accountId": "FID_IRA", "symbol": "TSLZ", "quantity": 8000.0, "lastPrice": 8.34, "currentValue": 66720.0, "costBasis": 66000.0, "assetClass": "US Equities", "isCoreCash": False, "asOf": "2026-12-30"},
              {"accountId": "FID_IRA", "symbol": "SPAXX", "quantity": 1100000.03, "lastPrice": 1.0, "currentValue": 1100000.03, "assetClass": "Cash & Core", "isCoreCash": True, "asOf": "2026-12-30"},
              {"accountId": "FID_ALLCASH", "symbol": "SPAXX", "quantity": 200000.0, "lastPrice": 1.0, "currentValue": 200000.0, "assetClass": "Cash & Core", "isCoreCash": True, "asOf": "2026-12-30"},
              {"accountId": "SCH_401K", "symbol": "69355NPP4", "description": "PNC BANK 4.8%27CD", "quantity": 5000.0, "lastPrice": 99.9428, "prevClose": 99.9428, "currentValue": 499714.0, "assetClass": "Cash & Core", "isCoreCash": False, "asOf": "2026-12-30"},
              {"accountId": "SCH_401K", "symbol": "ETHD", "quantity": 1000.0, "lastPrice": 50.10, "currentValue": 50100.0, "costBasis": 51000.0, "assetClass": "Crypto & Digital", "isCoreCash": False, "asOf": "2026-12-30"},
              {"accountId": "SCH_401K", "symbol": "TSLZ", "quantity": 7978.5563, "lastPrice": 8.15, "currentValue": 65025.23, "costBasis": 66000.0, "assetClass": "US Equities", "isCoreCash": False, "asOf": "2026-12-30"},
          ],
          "transactions": [
              {"id": "tx_fid_sell_1", "date": "2026-12-29", "accountId": "FID_IRA", "category": "trade_sell", "action": "SELL", "symbol": "SOXX", "quantity": -7906.0, "amount": 1100000.0},
              {"id": "tx_fid_allcash", "date": "2026-12-29", "accountId": "FID_ALLCASH", "category": "trade_sell", "action": "SELL", "symbol": "SOXX", "quantity": -1400.0, "amount": 200000.0},
              {"id": "tx_sch_sell_1", "date": "2026-12-29", "accountId": "SCH_401K", "category": "trade_sell", "action": "SELL", "symbol": "SOXX", "quantity": -3680.0, "amount": 518697.27},
          ],
          "orders": [],
          "balanceHistory": [
              {"date": "2026-12-30", "accountId": "FID_IRA", "balance": 1218090.03, "cash": 1100000.03, "invested": 118090.0, "source": "snaptrade_api"},
              {"date": "2026-12-30", "accountId": "FID_ALLCASH", "balance": 200000.0, "cash": 200000.0, "invested": 0.0, "source": "snaptrade_api"},
              {"date": "2026-12-29", "accountId": "FID_401K", "balance": 536656.86, "source": "snaptrade_api", "eodSnapshot": True},
              {"date": "2026-12-30", "accountId": "FID_401K", "balance": 536704.74, "cash": 0.0, "invested": 536704.74, "source": "snaptrade_api"},
              {"date": "2026-12-30", "accountId": "SCH_401K", "balance": 615779.56, "cash": 500653.92, "invested": 115125.64, "source": "snaptrade_api"},
          ],
      }
      # Re-align FID_IRA pre-quote currentValue to match broker prices before ingest (just like SnapTrade sync)
      parsed_today["accounts"]["FID_IRA"]["currentValue"] = 1218090.03
      parsed_today["accounts"]["FID_IRA"]["investedValue"] = 118090.0
      enrich_positions_with_quotes(parsed_today["positions"], transactions=parsed_today["transactions"], fetcher=lambda s: quotes, force=True)

      store.ingest_parsed(parsed_today)
      _, v_after = store.snapshot()

      # 1. FID_IRA yesterday calibrated from stale $1,231,038.24 -> exact post-trade $1,218,090.03; Today's Change == -$2,790.00!
      fid_prev = next(pt for pt in v_after["balanceHistory"] if pt["accountId"] == "FID_IRA" and pt["date"] == "2026-12-29")
      self.assertAlmostEqual(fid_prev["balance"], 1218090.03, places=2)
      self.assertTrue(fid_prev.get("prevCloseCalibrated"))
      self.assertAlmostEqual(v_after["accounts"]["FID_IRA"]["dayGain"], -2790.0, places=2)

      # 2. FID_ALLCASH yesterday calibrated from stale $195,000 -> $200,000; Today's Change == $0.00!
      ac_prev = next(pt for pt in v_after["balanceHistory"] if pt["accountId"] == "FID_ALLCASH" and pt["date"] == "2026-12-29")
      self.assertAlmostEqual(ac_prev["balance"], 200000.0, places=2)
      self.assertAlmostEqual(v_after["accounts"]["FID_ALLCASH"]["dayGain"], 0.0, places=2)

      # 3. FID_401K settled non-fallback eodSnapshot superseded stale delayed Dec 29 intraday point -> +$47.88!
      f4_prev = next(pt for pt in v_after["balanceHistory"] if pt["accountId"] == "FID_401K" and pt["date"] == "2026-12-29")
      self.assertAlmostEqual(f4_prev["balance"], 536656.86, places=2)
      self.assertAlmostEqual(v_after["accounts"]["FID_401K"]["dayGain"], 47.88, places=2)

      # 4. SCH_401K (already post-trade on Dec 29 with CD 69355NPP4 in cashValue): NEVER double-counted CD, preserves +$939.92 cash interest!
      sch_prev = next(pt for pt in v_after["balanceHistory"] if pt["accountId"] == "SCH_401K" and pt["date"] == "2026-12-29")
      self.assertAlmostEqual(sch_prev["balance"], 617625.16, places=2)
      self.assertFalse(sch_prev.get("prevCloseCalibrated"))
      self.assertAlmostEqual(v_after["accounts"]["SCH_401K"]["dayGain"], -1845.60, places=2)

  def test_58_wifi_sync_two_device_encrypted_merge_rate_limit_and_udp_discovery(self) -> None:
    import socket as _sock
    from py.server import VaultStore
    from py.wifi_sync import (
        WifiSyncError,
        WifiSyncManager,
        discover_lan_peers,
        generate_pairing_passphrase,
        parse_peer_input,
    )

    # 1. Pairing URL / address parsing
    self.assertEqual(parse_peer_input("192.168.1.42"), ("http://192.168.1.42:8785", None))
    self.assertEqual(parse_peer_input("192.168.1.42:9001"), ("http://192.168.1.42:9001", None))
    self.assertEqual(
        parse_peer_input("mnw-wifi://192.168.1.42:8785#ABCD-1234-EFGH-5678"),
        ("http://192.168.1.42:8785", "ABCD-1234-EFGH-5678"),
    )
    gen_key = generate_pairing_passphrase()
    self.assertEqual(len(gen_key), 19)  # XXXX-XXXX-XXXX-XXXX

    # Pick an ephemeral free UDP port for isolated discovery test
    with _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM) as tmp_u:
      tmp_u.bind(("127.0.0.1", 0))
      udp_port = tmp_u.getsockname()[1]

    class _CfgStub:
      def __init__(self, init=None):
        self.cfg = init
      def export_raw_config(self):
        return json.loads(json.dumps(self.cfg)) if self.cfg else None
      def import_raw_config(self, raw):
        self.cfg = json.loads(json.dumps(raw))

    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      # Desktop host vault
      store_desk = VaultStore(p / "desk" / "vault.json")
      store_desk.replace_or_update({
          "replaceFull": True,
          "vault": {
              **empty_vault(),
              "updatedAt": "2026-12-30T18:00:00Z",
              "accounts": {
                  "DESK_FID": {
                      "id": "DESK_FID", "name": "Desktop Roth", "institution": "Fidelity",
                      "type": "Roth IRA", "taxBucket": "tax_free", "currentValue": 200000.0, "asOf": "2026-12-30",
                  },
              },
              "settings": {**empty_vault()["settings"], "spendingCategoryOverrides": {"tx_d": "Travel"}},
          },
      })
      st_desk = _CfgStub({"clientId": "st_desk_id", "consumerKey": "st_desk_key", "updatedAt": "2026-12-30T10:00:00Z"})
      pl_desk = _CfgStub(None)
      mgr_desk = WifiSyncManager(
          config_path=p / "desk" / "wifi_sync_config.json",
          vault_store=store_desk,
          backup_dir=p / "desk" / "backups",
          config_providers={"snaptrade": st_desk, "plaid": pl_desk},
          kdf_iterations=10_000,
          bind_host="127.0.0.1",
          discovery_port=udp_port,
          enable_discovery_socket=True,
      )

      # Android client vault
      store_mob = VaultStore(p / "mob" / "vault.json")
      store_mob.replace_or_update({
          "replaceFull": True,
          "vault": {
              **empty_vault(),
              "updatedAt": "2026-12-30T18:05:00Z",
              "accounts": {
                  "MOB_BOA": {
                      "id": "MOB_BOA", "name": "Mobile BoA", "institution": "Bank of America",
                      "type": "Checking", "taxBucket": "cash", "currentValue": 25000.0, "asOf": "2026-12-30",
                  },
              },
              "settings": {**empty_vault()["settings"], "holdingClassOverrides": {"ETHT": "Crypto"}},
          },
      })
      st_mob = _CfgStub(None)
      pl_mob = _CfgStub({"clientId": "pl_mob_id", "secret": "pl_mob_sec", "items": [{"itemId": "it_1", "lastSyncAt": "2026-12-30T12:00:00Z"}], "updatedAt": "2026-12-30T12:00:00Z"})
      mgr_mob = WifiSyncManager(
          config_path=p / "mob" / "wifi_sync_config.json",
          vault_store=store_mob,
          backup_dir=p / "mob" / "backups",
          config_providers={"snaptrade": st_mob, "plaid": pl_mob},
          kdf_iterations=10_000,
          android_mode=True,
          bind_host="127.0.0.1",
          discovery_port=udp_port,
          enable_discovery_socket=False,
      )

      try:
        # Enable host on Desktop with ephemeral TCP port (0)
        st_d = mgr_desk.configure(
            device_name="Jing Desktop",
            host_enabled=True,
            port=0,
            passphrase="HOME-WIFI-SECRET-99",
            sync_configs=True,
        )
        self.assertTrue(st_d["hostListening"])
        host_port = mgr_desk.actual_listen_port()
        self.assertGreater(host_port, 0)
        # Verify 0600 file perms & passphrase redaction
        self.assertEqual((p / "desk" / "wifi_sync_config.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("HOME-WIFI-SECRET-99", json.dumps(st_d))

        # Verify UDP discovery replies with Desktop peer
        found_peers = discover_lan_peers(
            timeout_sec=0.5,
            discovery_port=udp_port,
            self_device_id=mgr_mob.public_status()["deviceId"],
            broadcast_targets=["127.0.0.1"],
        )
        self.assertEqual(len(found_peers), 1)
        self.assertEqual(found_peers[0]["deviceName"], "Jing Desktop")
        self.assertEqual(found_peers[0]["port"], host_port)

        # Verify /wifi-sync/ping returns safe metadata only
        ping_res = mgr_mob.ping_peer(f"127.0.0.1:{host_port}")
        self.assertEqual(ping_res["deviceName"], "Jing Desktop")
        self.assertNotIn("Desktop Roth", json.dumps(ping_res))

        # Verify wrong passphrase rejected with HTTP 403, and 5 failures trigger HTTP 429 rate-limit!
        mgr_mob.configure(peer_url=f"127.0.0.1:{host_port}", passphrase="WRONG-PASSWORD", sync_configs=True)
        for _ in range(5):
          with self.assertRaises(WifiSyncError) as ctx_err:
            mgr_mob.sync_with_peer_now()
          self.assertEqual(ctx_err.exception.status, 403)
        with self.assertRaises(WifiSyncError) as ctx_rl:
          mgr_mob.sync_with_peer_now()
        self.assertEqual(ctx_rl.exception.status, 429)

        # Clear rate limit window for clean valid-passphrase sync test
        mgr_desk._auth_failures.clear()

        # Pair Android with 1-line mnw-wifi:// pairing code (imports passphrase automatically!)
        mgr_mob.configure(peer_url=f"mnw-wifi://127.0.0.1:{host_port}#HOME-WIFI-SECRET-99", sync_configs=True)
        summary, _ = mgr_mob.sync_with_peer_now()
        self.assertEqual(summary["action"], "merged_both")
        self.assertEqual(summary["accountsCount"], 2)

        # BOTH Desktop AND Android now hold the exact merged 2-account vault + BOTH overrides + BOTH encrypted API configs!
        _, v_d_after = store_desk.snapshot()
        _, v_m_after = store_mob.snapshot()
        for v_chk in (v_d_after, v_m_after):
          self.assertIn("DESK_FID", v_chk["accounts"])
          self.assertIn("MOB_BOA", v_chk["accounts"])
          self.assertEqual(v_chk["settings"]["spendingCategoryOverrides"]["tx_d"], "Travel")
          self.assertEqual(v_chk["settings"]["holdingClassOverrides"]["ETHT"], "Crypto")
        self.assertEqual(st_mob.cfg["clientId"], "st_desk_id")
        self.assertEqual(pl_desk.cfg["clientId"], "pl_mob_id")

        # Rolling pre-merge safety backups created on BOTH devices with 0600 permissions
        self.assertGreaterEqual(len(list((p / "desk" / "backups").glob("pre_wifi_sync_*.json"))), 1)
        self.assertGreaterEqual(len(list((p / "mob" / "backups").glob("pre_wifi_sync_*.json"))), 1)
      finally:
        mgr_desk.stop_auto_sync()
        mgr_mob.stop_auto_sync()

  def test_59_wifi_sync_http_endpoints_and_backup_roundtrip(self) -> None:
    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      srv_host = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=p / "h" / "vault.json", imports_dir=p / "h" / "imp", archive_dir=p / "h" / "arch",
          snaptrade_config_path=p / "h" / "st.json", plaid_config_path=p / "h" / "pl.json",
          ai_config_path=p / "h" / "ai.json", gdrive_config_path=p / "h" / "gd.json",
          wifi_config_path=p / "h" / "wf.json", wifi_bind_host="127.0.0.1",
          wifi_enable_discovery_socket=False, wifi_kdf_iterations=10_000,
          quote_fetcher=None,
      )
      srv_cli = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=p / "c" / "vault.json", imports_dir=p / "c" / "imp", archive_dir=p / "c" / "arch",
          snaptrade_config_path=p / "c" / "st.json", plaid_config_path=p / "c" / "pl.json",
          ai_config_path=p / "c" / "ai.json", gdrive_config_path=p / "c" / "gd.json",
          wifi_config_path=p / "c" / "wf.json", wifi_bind_host="127.0.0.1",
          wifi_enable_discovery_socket=False, wifi_kdf_iterations=10_000,
          quote_fetcher=None, android_mode=True,
      )
      threading.Thread(target=srv_host.serve_forever, daemon=True).start()
      threading.Thread(target=srv_cli.serve_forever, daemon=True).start()
      h_base = f"http://127.0.0.1:{srv_host.server_address[1]}"
      c_base = f"http://127.0.0.1:{srv_cli.server_address[1]}"

      def _post(url: str, payload: dict) -> dict:
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as r:
          return json.loads(r.read().decode("utf-8"))

      try:
        # Populate host vault
        srv_host.vault_store.replace_or_update({
            "replaceFull": True,
            "vault": {
                **empty_vault(),
                "accounts": {"H1": {"id": "H1", "name": "Host IRA", "institution": "Fidelity", "type": "Roth IRA", "taxBucket": "tax_free", "currentValue": 150000.0, "asOf": "2026-12-30"}},
            },
        })
        # Generate key & enable Host on ephemeral port 0
        key_res = _post(f"{h_base}/api/wifi-sync/generate-key", {})
        key_val = key_res["passphrase"]
        cfg_h = _post(f"{h_base}/api/wifi-sync/config", {
            "deviceName": "Home PC", "hostEnabled": True, "port": 0, "passphrase": key_val,
        })
        self.assertTrue(cfg_h["ok"] and cfg_h["wifiSync"]["hostListening"])
        self.assertNotIn(key_val, json.dumps(cfg_h))
        lan_port = cfg_h["wifiSync"]["port"]

        pair_info = _post(f"{h_base}/api/wifi-sync/pairing-code", {})
        self.assertTrue(pair_info["pairingCode"].startswith("mnw-wifi://"))

        # Pair Android client using mnw-wifi://127.0.0.1:<port>#<key>
        cfg_c = _post(f"{c_base}/api/wifi-sync/config", {
            "peerUrl": f"mnw-wifi://127.0.0.1:{lan_port}#{key_val}",
        })
        self.assertTrue(cfg_c["ok"] and cfg_c["wifiSync"]["peerReady"])

        ping_c = _post(f"{c_base}/api/wifi-sync/ping", {})
        self.assertTrue(ping_c["ok"] and ping_c["deviceName"] == "Home PC")

        sync_c = _post(f"{c_base}/api/wifi-sync/sync?wait=1", {})
        self.assertTrue(sync_c["ok"])
        self.assertIn("H1", sync_c["vault"]["accounts"])

        # Full backup export includes wifiSyncConfig
        bak = _post(f"{c_base}/api/backup/export", {})
        self.assertEqual(bak["backup"]["wifiSyncConfig"]["peerUrl"], f"http://127.0.0.1:{lan_port}")

        # Disconnect stops listener cleanly
        disc_h = _post(f"{h_base}/api/wifi-sync/disconnect", {})
        self.assertFalse(disc_h["wifiSync"]["hostListening"])
      finally:
        srv_host.wifi_mgr.stop_auto_sync()
        srv_cli.wifi_mgr.stop_auto_sync()
        srv_host.shutdown()
        srv_host.server_close()
        srv_cli.shutdown()
        srv_cli.server_close()

  def test_60_github_sync_private_guard_cas_409_blob_fallback_and_encrypted_configs(self) -> None:
    import hashlib
    from py.gdrive_sync import encrypt_sync_payload
    from py.github_sync import (
        GitHubContentsClient,
        GitHubSyncError,
        GitHubSyncManager,
        parse_github_repo,
        sanitize_github_file_path,
    )
    from py.server import VaultStore

    self.assertEqual(parse_github_repo("https://github.com/alice/my-vault.git"), ("alice", "my-vault"))
    self.assertEqual(parse_github_repo("my-vault", default_owner="alice"), ("alice", "my-vault"))
    self.assertEqual(sanitize_github_file_path("/nested/vault.enc"), "nested/vault.enc")
    with self.assertRaises(ValueError):
      sanitize_github_file_path("../secret.enc")

    gh_state: dict[str, object] = {
        "repos": {
            "alice/public-code": {"full_name": "alice/public-code", "private": False, "default_branch": "main"},
        },
        "files": {},  # (repo, path) -> {sha, bytes, commit_sha}
        "blobs": {},  # sha -> bytes
        "omit_inline_once": False,
        "inject_409_once": False,
        "race_bytes": None,
        "seq": 0,
    }

    def _mock_gh(method: str, url: str, *, headers=None, body=None, timeout=30.0):
      p = urlparse(url).path
      if p == "/user":
        return (200, {}, json.dumps({"login": "alice", "name": "Alice"}).encode("utf-8"))
      if p == "/user/repos" and method == "POST":
        req_o = json.loads((body or b"{}").decode("utf-8"))
        full = f"alice/{req_o['name']}"
        info = {"full_name": full, "private": bool(req_o.get("private")), "default_branch": "main"}
        gh_state["repos"][full] = info  # type: ignore[index]
        return (201, {}, json.dumps(info).encode("utf-8"))
      if p.startswith("/repos/"):
        parts = p[len("/repos/"):].split("/")
        full = f"{parts[0]}/{parts[1]}"
        if len(parts) == 2 and method == "GET":
          info = gh_state["repos"].get(full)  # type: ignore[union-attr]
          if not info:
            return (404, {}, b'{"message":"Not Found"}')
          return (200, {}, json.dumps(info).encode("utf-8"))
        if len(parts) >= 4 and parts[2] == "contents":
          fpath = "/".join(parts[3:])
          fkey = (full, fpath)
          if method == "GET":
            fobj = gh_state["files"].get(fkey)  # type: ignore[union-attr]
            if not fobj:
              return (404, {}, b'{"message":"Not Found"}')
            resp_o = {"type": "file", "sha": fobj["sha"], "size": len(fobj["bytes"]), "encoding": "base64"}
            if gh_state["omit_inline_once"]:
              gh_state["omit_inline_once"] = False
              resp_o["content"] = ""  # Forces Git Blobs API fallback (>1 MiB files)!
            else:
              resp_o["content"] = base64.b64encode(fobj["bytes"]).decode("ascii")
            return (200, {}, json.dumps(resp_o).encode("utf-8"))
          if method == "PUT":
            req_o = json.loads((body or b"{}").decode("utf-8"))
            if gh_state["inject_409_once"] and gh_state["race_bytes"] is not None:
              gh_state["inject_409_once"] = False
              rb = gh_state["race_bytes"]
              rsha = hashlib.sha1(rb).hexdigest()
              gh_state["files"][fkey] = {"sha": rsha, "bytes": rb, "commit_sha": "c_race"}  # type: ignore[index]
              gh_state["blobs"][rsha] = rb  # type: ignore[index]
              return (409, {}, b'{"message":"mynetworth_vault.enc does not match expected sha"}')
            existing = gh_state["files"].get(fkey)  # type: ignore[union-attr]
            if existing and req_o.get("sha") != existing["sha"]:
              return (409, {}, b'{"message":"sha mismatch"}')
            raw_b = base64.b64decode(req_o["content"])
            gh_state["seq"] = int(gh_state["seq"]) + 1  # type: ignore[arg-type]
            bsha = hashlib.sha1(raw_b).hexdigest()
            csha = f"commit_{gh_state['seq']}"
            gh_state["files"][fkey] = {"sha": bsha, "bytes": raw_b, "commit_sha": csha}  # type: ignore[index]
            gh_state["blobs"][bsha] = raw_b  # type: ignore[index]
            return (200, {}, json.dumps({
                "content": {"sha": bsha, "size": len(raw_b)},
                "commit": {"sha": csha},
            }).encode("utf-8"))
          if method == "DELETE":
            gh_state["files"].pop(fkey, None)  # type: ignore[union-attr]
            return (200, {}, b"{}")
        if len(parts) == 5 and parts[2] == "git" and parts[3] == "blobs" and method == "GET":
          bsha = parts[4]
          rb = gh_state["blobs"].get(bsha)  # type: ignore[union-attr]
          if rb is None:
            return (404, {}, b"{}")
          return (200, {}, json.dumps({"sha": bsha, "encoding": "base64", "content": base64.b64encode(rb).decode("ascii")}).encode("utf-8"))
      return (404, {}, b"{}")

    class _CfgStub:
      def __init__(self, init=None):
        self.cfg = init
      def export_raw_config(self):
        return json.loads(json.dumps(self.cfg)) if self.cfg else None
      def import_raw_config(self, raw):
        self.cfg = json.loads(json.dumps(raw))

    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      store_a = VaultStore(p / "a" / "vault.json")
      store_a.replace_or_update({
          "replaceFull": True,
          "vault": {
              **empty_vault(),
              "accounts": {"A1": {"id": "A1", "name": "Roth", "institution": "Fidelity", "type": "Roth IRA", "taxBucket": "tax_free", "currentValue": 180000.0, "asOf": "2026-12-30"}},
              "settings": {**empty_vault()["settings"], "spendingCategoryOverrides": {"tx_a": "Travel"}},
          },
      })
      st_a = _CfgStub({"clientId": "st_gh_id", "consumerKey": "st_gh_key", "updatedAt": "2026-12-30T10:00:00Z"})
      gh_client = GitHubContentsClient(http_requester=_mock_gh)
      mgr_a = GitHubSyncManager(
          config_path=p / "a" / "github_sync_config.json",
          vault_store=store_a,
          backup_dir=p / "a" / "backups",
          client=gh_client,
          config_providers={"snaptrade": st_a},
          kdf_iterations=10_000,
      )

      # 1. Public repository MUST be strictly rejected!
      with self.assertRaises(GitHubSyncError) as ctx_pub:
        mgr_a.configure(repo="alice/public-code", token="ghp_secret_tok", passphrase="gh-vault-pass")
      self.assertIn("PUBLIC", str(ctx_pub.exception))

      # 2. Create private repo automatically when create_if_missing=True
      st_cfg = mgr_a.configure(
          repo="mynetworth-private-vault",
          token="ghp_secret_tok",
          passphrase="gh-vault-pass",
          sync_configs=True,
          create_if_missing=True,
      )
      self.assertTrue(st_cfg["createdRepo"] and st_cfg["ready"] and st_cfg["repoPrivate"])
      self.assertEqual(st_cfg["fullRepo"], "alice/mynetworth-private-vault")
      self.assertEqual((p / "a" / "github_sync_config.json").stat().st_mode & 0o777, 0o600)
      self.assertNotIn("ghp_secret_tok", json.dumps(st_cfg))
      self.assertNotIn("gh-vault-pass", json.dumps(st_cfg))

      # 3. Initial encrypted commit from Desktop
      s1, _ = mgr_a.sync_now()
      self.assertEqual(s1["action"], "initial_upload")
      # Verify stored bytes on GitHub are opaque MNWENC1 ciphertext
      stored_b = gh_state["files"][("alice/mynetworth-private-vault", "mynetworth_vault.enc")]["bytes"]  # type: ignore[index]
      self.assertTrue(stored_b.startswith(b"MNWENC1\x01"))
      self.assertNotIn(b"Fidelity", stored_b)

      # 4. Android pulls via Git Blobs API fallback (>1 MiB path) & receives encrypted vault + SnapTrade config
      gh_state["omit_inline_once"] = True
      store_b = VaultStore(p / "b" / "vault.json")
      st_b = _CfgStub(None)
      mgr_b = GitHubSyncManager(
          config_path=p / "b" / "github_sync_config.json",
          vault_store=store_b,
          backup_dir=p / "b" / "backups",
          client=gh_client,
          config_providers={"snaptrade": st_b},
          kdf_iterations=10_000,
          android_mode=True,
      )
      mgr_b.configure(repo="alice/mynetworth-private-vault", token="ghp_secret_tok", passphrase="gh-vault-pass", sync_configs=True)
      s2, _ = mgr_b.sync_now()
      self.assertEqual(s2["action"], "pulled")
      self.assertIn("A1", store_b.snapshot()[1]["accounts"])
      self.assertEqual(st_b.cfg["clientId"], "st_gh_id")

      # 5. Concurrent HTTP 409 Conflict CAS retry preserves BOTH Desktop & Android edits!
      store_b.replace_or_update({"settings": {"holdingClassOverrides": {"ETHD": "Crypto"}}})
      _, v_b_race = store_b.snapshot()
      gh_state["race_bytes"] = encrypt_sync_payload(
          {"format": "mynetworth_github_sync_v1", "vault": v_b_race},
          "gh-vault-pass",
          kdf_iterations=10_000,
      )
      gh_state["inject_409_once"] = True

      store_a.replace_or_update({"settings": {"spendingCategoryOverrides": {"tx_a": "Travel", "tx_desk2": "Groceries"}}})
      s3, _ = mgr_a.sync_now()
      self.assertEqual(s3["attempts"], 2)
      _, v_a_final = store_a.snapshot()
      self.assertEqual(v_a_final["settings"]["holdingClassOverrides"]["ETHD"], "Crypto")
      self.assertEqual(v_a_final["settings"]["spendingCategoryOverrides"]["tx_desk2"], "Groceries")
      self.assertGreaterEqual(len(list((p / "a" / "backups").glob("pre_github_sync_*.json"))), 1)

  def test_61_github_sync_http_endpoints_and_backup_roundtrip(self) -> None:
    import hashlib
    from py.github_sync import GitHubContentsClient

    files_db: dict[str, dict[str, object]] = {}

    def _mock_gh(method: str, url: str, *, headers=None, body=None, timeout=30.0):
      p = urlparse(url).path
      if p == "/user":
        return (200, {}, b'{"login":"bob"}')
      if p == "/repos/bob/priv-vault" and method == "GET":
        return (200, {}, b'{"full_name":"bob/priv-vault","private":true,"default_branch":"main"}')
      if p.startswith("/repos/bob/priv-vault/contents/"):
        fp = p.split("/contents/", 1)[1]
        if method == "GET":
          f = files_db.get(fp)
          if not f:
            return (404, {}, b'{"message":"Not Found"}')
          return (200, {}, json.dumps({"type": "file", "sha": f["sha"], "size": len(f["bytes"]), "encoding": "base64", "content": base64.b64encode(f["bytes"]).decode("ascii")}).encode("utf-8"))
        if method == "PUT":
          ro = json.loads((body or b"{}").decode("utf-8"))
          rb = base64.b64decode(ro["content"])
          sha = hashlib.sha1(rb).hexdigest()
          files_db[fp] = {"sha": sha, "bytes": rb}
          return (200, {}, json.dumps({"content": {"sha": sha, "size": len(rb)}, "commit": {"sha": "c1"}}).encode("utf-8"))
        if method == "DELETE":
          files_db.pop(fp, None)
          return (200, {}, b"{}")
      return (404, {}, b"{}")

    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      srv = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=p / "vault.json", imports_dir=p / "imp", archive_dir=p / "arch",
          snaptrade_config_path=p / "st.json", plaid_config_path=p / "pl.json",
          ai_config_path=p / "ai.json", gdrive_config_path=p / "gd.json",
          wifi_config_path=p / "wf.json", wifi_enable_discovery_socket=False,
          github_config_path=p / "gh.json",
          github_client=GitHubContentsClient(http_requester=_mock_gh),
          github_kdf_iterations=10_000,
          quote_fetcher=None,
      )
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base = f"http://127.0.0.1:{srv.server_address[1]}"

      def _post(path_s: str, obj: dict) -> dict:
        req = urllib.request.Request(
            f"{base}{path_s}", data=json.dumps(obj).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as r:
          return json.loads(r.read().decode("utf-8"))

      try:
        r1 = _post("/api/github-sync/config", {
            "repo": "bob/priv-vault", "token": "ghp_bob_secret", "passphrase": "bob-pass-123",
        })
        self.assertTrue(r1["ok"] and r1["githubSync"]["ready"])
        self.assertNotIn("ghp_bob_secret", json.dumps(r1))
        self.assertNotIn("bob-pass-123", json.dumps(r1))

        r2 = _post("/api/github-sync/sync?wait=1", {})
        self.assertTrue(r2["ok"] and "mynetworth_vault.enc" in files_db)

        bak = _post("/api/backup/export", {})
        self.assertEqual(bak["backup"]["githubSyncConfig"]["repo"], "priv-vault")

        r3 = _post("/api/github-sync/disconnect", {"deleteRemote": True})
        self.assertTrue(r3["ok"] and not r3["githubSync"]["configured"])
        self.assertEqual(len(files_db), 0)
      finally:
        srv.shutdown()
        srv.server_close()

  def test_62_android_app_updater_github_releases_sha256_tamper_and_fallback(self) -> None:
    """Verify AndroidAppUpdateManager release parsing, version comparison, SHA-256 verification,
    tamper/magic/host rejection, cached APK reuse, and GitHub Actions fallback."""
    import hashlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from py.app_updater import (
        AndroidAppUpdateManager,
        AppUpdateError,
        GitHubReleaseUpdaterClient,
        is_newer_version,
        parse_version_tuple,
    )

    self.assertEqual(parse_version_tuple("android-v1.0.53"), (1, 0, 53))
    self.assertTrue(is_newer_version(52, "1.0.52", 53, "1.0.53"))
    self.assertFalse(is_newer_version(53, "1.0.53", 53, "1.0.53"))
    self.assertFalse(is_newer_version(54, "1.0.54", 53, "1.0.53"))
    self.assertTrue(is_newer_version(0, "1.0.52", 0, "1.0.53"))

    apk_bytes = b"PK\x03\x04" + (b"MYNETWORTH_ANDROID_APK_PAYLOAD_" * 256)
    apk_sha256 = hashlib.sha256(apk_bytes).hexdigest()
    mode = {"scenario": "release", "tamper": False, "bad_magic": False}

    class _MockGitHubHandler(BaseHTTPRequestHandler):
      def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

      def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

      def do_GET(self) -> None:  # noqa: N802
        base_u = f"http://127.0.0.1:{self.server.server_address[1]}"
        if self.path.startswith("/repos/testowner/MyNetworth/releases"):
          if mode["scenario"] == "actions_only":
            self._send(200, "application/json", b"[]")
            return
          releases = [
              {
                  "tag_name": "android-v1.0.40",
                  "name": "MyNetWorth Standalone Android v1.0.40",
                  "draft": False,
                  "published_at": "2026-12-20T00:00:00Z",
                  "html_url": "https://github.com/testowner/MyNetworth/releases/tag/android-v1.0.40",
                  "assets": [
                      {"name": "MyNetWorth-v1.0.40-release.apk", "size": 10000, "browser_download_url": f"{base_u}/dl/old.apk"},
                  ],
              },
              {
                  "tag_name": "android-latest",
                  "name": "MyNetWorth Standalone Android v1.0.60",
                  "draft": False,
                  "published_at": "2026-12-30T23:55:00Z",
                  "html_url": "https://github.com/testowner/MyNetworth/releases/tag/android-latest",
                  "body": "Latest signed release APK",
                  "assets": [
                      {"name": "android-update.json", "size": 400, "browser_download_url": f"{base_u}/dl/android-update.json"},
                      {"name": "MyNetWorth.apk", "size": len(apk_bytes), "browser_download_url": f"{base_u}/dl/MyNetWorth.apk"},
                  ],
              },
          ]
          self._send(200, "application/json", json.dumps(releases).encode("utf-8"))
          return
        if self.path == "/dl/android-update.json":
          manifest = {
              "versionCode": 60,
              "versionName": "1.0.60",
              "commit": "abc1234",
              "commitMessage": "Add in-app Android APK updater",
              "publishedAt": "2026-12-30T23:55:00Z",
              "signedRelease": True,
              "apkName": "MyNetWorth.apk",
              "apkSize": len(apk_bytes),
              "sha256": apk_sha256,
              "tag": "android-latest",
              "downloadUrl": f"{base_u}/dl/MyNetWorth.apk",
              "releaseUrl": "https://github.com/testowner/MyNetworth/releases/tag/android-latest",
          }
          self._send(200, "application/json", json.dumps(manifest).encode("utf-8"))
          return
        if self.path == "/dl/MyNetWorth.apk":
          if mode["bad_magic"]:
            self._send(200, "application/octet-stream", b"NOT_A_ZIP_FILE_AT_ALL" * 100)
          elif mode["tamper"]:
            self._send(200, "application/octet-stream", apk_bytes[:-4] + b"XXXX")
          else:
            self._send(200, "application/octet-stream", apk_bytes)
          return
        if self.path.startswith("/repos/testowner/MyNetworth/actions/workflows/android-apk.yml/runs"):
          runs = {
              "workflow_runs": [{
                  "run_number": 65,
                  "html_url": "https://github.com/testowner/MyNetworth/actions/runs/999",
                  "head_sha": "deadbeef1234",
                  "updated_at": "2026-12-30T23:59:00Z",
                  "head_commit": {"message": "CI build 65"},
              }]
          }
          self._send(200, "application/json", json.dumps(runs).encode("utf-8"))
          return
        self._send(404, "application/json", b'{"message":"Not Found"}')

    gh_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockGitHubHandler)
    threading.Thread(target=gh_srv.serve_forever, daemon=True).start()
    gh_base = f"http://127.0.0.1:{gh_srv.server_address[1]}"

    try:
      with tempfile.TemporaryDirectory() as td:
        upd_dir = Path(td) / "updates"
        client = GitHubReleaseUpdaterClient(api_base=gh_base)

        # Untrusted non-GitHub HTTPS host must be rejected
        with self.assertRaises(AppUpdateError):
          client.download_apk_to_file("https://evil.example.com/fake.apk", upd_dir / "bad.apk")

        mgr = AndroidAppUpdateManager(
            updates_dir=upd_dir,
            repo="testowner/MyNetworth",
            current_version_code=52,
            current_version_name="1.0.52",
            android_mode=True,
            client=client,
        )

        # 1. Check selects highest release (v1.0.60 over v1.0.40) and marks updateAvailable=True
        st = mgr.check_for_update()
        self.assertTrue(st["updateAvailable"])
        self.assertEqual(st["latestVersionCode"], 60)
        self.assertEqual(st["latestVersionName"], "1.0.60")
        self.assertEqual(st["apkSha256"], apk_sha256)
        self.assertTrue(st["signedRelease"])
        self.assertEqual(st["source"], "release")

        # 2. Tampered SHA-256 download must fail & remove tmp file
        mode["tamper"] = True
        mgr.start_download_async()
        for _ in range(50):
          if not mgr.public_status()["downloading"]:
            break
          time.sleep(0.05)
        st_bad = mgr.public_status()
        self.assertIn("SHA-256", st_bad["lastError"])
        self.assertEqual(st_bad["downloadedApkPath"], "")

        # 3. Non-APK/ZIP magic bytes must be rejected
        mode["tamper"] = False
        mode["bad_magic"] = True
        mgr.start_download_async()
        for _ in range(50):
          if not mgr.public_status()["downloading"]:
            break
          time.sleep(0.05)
        self.assertIn("not a valid", mgr.public_status()["lastError"].lower())

        # 4. Valid download verifies SHA-256, saves verified APK, and reuses cache on next check
        mode["bad_magic"] = False
        mgr.start_download_async()
        for _ in range(50):
          if not mgr.public_status()["downloading"]:
            break
          time.sleep(0.05)
        st_ok = mgr.public_status()
        self.assertEqual(st_ok["lastError"], "")
        self.assertEqual(st_ok["downloadProgress"], 100)
        self.assertTrue(Path(st_ok["downloadedApkPath"]).is_file())
        self.assertEqual(Path(st_ok["downloadedApkPath"]).read_bytes(), apk_bytes)

        # Updating installed version to 60 flips updateAvailable to False
        st_up = mgr.set_installed_version(60, "1.0.60")
        self.assertFalse(st_up["updateAvailable"])

        # 5. Actions-only fallback when zero GitHub Releases exist
        mode["scenario"] = "actions_only"
        mgr2 = AndroidAppUpdateManager(
            updates_dir=upd_dir,
            repo="testowner/MyNetworth",
            current_version_code=52,
            current_version_name="1.0.52",
            android_mode=True,
            client=client,
        )
        st_act = mgr2.check_for_update()
        self.assertTrue(st_act["updateAvailable"])
        self.assertEqual(st_act["source"], "actions_only")
        self.assertEqual(st_act["latestVersionCode"], 65)
        self.assertEqual(st_act["latestVersionName"], "1.0.65")
    finally:
      gh_srv.shutdown()
      gh_srv.server_close()

  def test_63_android_app_updater_http_endpoints_manifest_and_workflow(self) -> None:
    """Verify /api/android/update/* HTTP endpoints, AndroidManifest FileProvider & install
    permission, MainActivity bridge, EmbeddedServerManager version passing, and CI workflow."""
    import hashlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import urllib.request
    from py.app_updater import GitHubReleaseUpdaterClient
    from py.server import create_server

    # 1. Verify native Android configuration & GitHub Actions auto-release workflow
    manifest_xml = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    self.assertIn("android.permission.REQUEST_INSTALL_PACKAGES", manifest_xml)
    self.assertIn("androidx.core.content.FileProvider", manifest_xml)
    self.assertIn("@xml/file_paths", manifest_xml)

    file_paths_xml = (ROOT / "android/app/src/main/res/xml/file_paths.xml").read_text(encoding="utf-8")
    self.assertIn("mynetworth_data/updates/", file_paths_xml)

    main_kt = (ROOT / "android/app/src/main/java/com/mynetworth/app/MainActivity.kt").read_text(encoding="utf-8")
    for sym in ("fun getAppVersionCode()", "fun canInstallPackages()", "fun installApk(", "ACTION_MANAGE_UNKNOWN_APP_SOURCES", "FileProvider.getUriForFile"):
      self.assertIn(sym, main_kt)

    emb_kt = (ROOT / "android/app/src/main/java/com/mynetworth/app/EmbeddedServerManager.kt").read_text(encoding="utf-8")
    self.assertIn("getPackageVersion", emb_kt)

    wf_yml = (ROOT / ".github/workflows/android-apk.yml").read_text(encoding="utf-8")
    self.assertIn("android-update.json", wf_yml)
    self.assertIn("android-latest", wf_yml)
    self.assertIn("concurrency:", wf_yml)
    self.assertIn("retry_cmd()", wf_yml)
    # APKs must be uploaded before android-update.json so manifest never outruns APK bytes
    idx_apk_up = wf_yml.index('retry_cmd gh release upload "$TAG" dist-apk/*.apk --clobber')
    idx_json_up = wf_yml.index('retry_cmd gh release upload "$TAG" dist-apk/android-update.json --clobber', idx_apk_up)
    self.assertGreater(idx_json_up, idx_apk_up)

    # 2. Verify HTTP endpoints end-to-end
    apk_bytes = b"PK\x03\x04" + (b"HTTP_APK_DATA" * 300)
    apk_sha = hashlib.sha256(apk_bytes).hexdigest()

    class _MiniGh(BaseHTTPRequestHandler):
      def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

      def do_GET(self) -> None:  # noqa: N802
        bu = f"http://127.0.0.1:{self.server.server_address[1]}"
        if "/releases" in self.path:
          body = json.dumps([{
              "tag_name": "android-latest",
              "name": "MyNetWorth Android v1.0.77",
              "draft": False,
              "published_at": "2026-12-30T23:59:00Z",
              "html_url": "https://github.com/zhangjingforex/MyNetworth/releases/tag/android-latest",
              "assets": [
                  {"name": "android-update.json", "browser_download_url": f"{bu}/manifest.json"},
                  {"name": "MyNetWorth.apk", "size": len(apk_bytes), "browser_download_url": f"{bu}/MyNetWorth.apk"},
              ],
          }]).encode("utf-8")
          ctype = "application/json"
        elif self.path == "/manifest.json":
          body = json.dumps({
              "versionCode": 77, "versionName": "1.0.77", "sha256": apk_sha,
              "apkSize": len(apk_bytes), "downloadUrl": f"{bu}/MyNetWorth.apk",
              "commit": "1234567", "commitMessage": "Release 77",
          }).encode("utf-8")
          ctype = "application/json"
        else:
          body = apk_bytes
          ctype = "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    gh_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MiniGh)
    threading.Thread(target=gh_srv.serve_forever, daemon=True).start()
    gh_base = f"http://127.0.0.1:{gh_srv.server_address[1]}"

    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      srv = create_server(
          host="127.0.0.1", port=0, html_path=ROOT / "networth_dashboard.html",
          vault_path=p / "vault.json", imports_dir=p / "imp", archive_dir=p / "arch",
          snaptrade_config_path=p / "st.json", plaid_config_path=p / "pl.json",
          ai_config_path=p / "ai.json", gdrive_config_path=p / "gd.json",
          wifi_config_path=p / "wf.json", wifi_enable_discovery_socket=False,
          github_config_path=p / "gh.json",
          android_mode=True,
          app_version_code=52,
          app_version_name="1.0.52",
          app_update_client=GitHubReleaseUpdaterClient(api_base=gh_base),
          quote_fetcher=None,
      )
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      base = f"http://127.0.0.1:{srv.server_address[1]}"
      try:
        with urllib.request.urlopen(f"{base}/api/android/update/status", timeout=5) as r:
          st0 = json.loads(r.read().decode("utf-8"))
        self.assertTrue(st0["ok"] and st0["appUpdate"]["supported"])
        self.assertEqual(st0["appUpdate"]["currentVersionCode"], 52)

        req = urllib.request.Request(
            f"{base}/api/android/update/check",
            data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
          st1 = json.loads(r.read().decode("utf-8"))
        self.assertTrue(st1["ok"] and st1["appUpdate"]["updateAvailable"])
        self.assertEqual(st1["appUpdate"]["latestVersionCode"], 77)

        req_dl = urllib.request.Request(
            f"{base}/api/android/update/download",
            data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req_dl, timeout=10) as r:
          st2 = json.loads(r.read().decode("utf-8"))
        self.assertTrue(st2["ok"])

        for _ in range(50):
          with urllib.request.urlopen(f"{base}/api/android/update/status", timeout=5) as r:
            cur = json.loads(r.read().decode("utf-8"))["appUpdate"]
          if not cur["downloading"] and cur["downloadedApkPath"]:
            break
          time.sleep(0.05)
        self.assertEqual(cur["downloadProgress"], 100)
        self.assertTrue(Path(cur["downloadedApkPath"]).is_file())
        self.assertEqual(Path(cur["downloadedApkPath"]).read_bytes(), apk_bytes)
      finally:
        srv.shutdown()
        srv.server_close()
        gh_srv.shutdown()
        gh_srv.server_close()

  def test_64_fidelity_cd_module_fdic_sweep_double_count_and_self_heal(self) -> None:
    """Regression: Fidelity FDIC99* core cash sweeps must NEVER be misclassified as CDs;
    newly settled brokered CDs (e.g. 69355NPP4) + un-debited FDIC* sweeps must never double-count
    during live SnapTrade sync, CSV import, or startup/post-merge self-healing."""
    import copy
    from py.fidelity_cd import (
        estimate_cd_face_value,
        is_brokered_cd,
        is_fdic_core_sweep,
        is_trimmable_core_cash,
        reconcile_cd_positions_against_reported_total,
        repair_double_counted_cd_accounts,
    )
    from py.fidelity_parser import parse_fidelity_file
    from py.snaptrade_client import fetch_and_normalize_snaptrade, repair_snaptrade_vault_anomalies
    from py.state_schema import empty_vault, is_cd_position

    # 1. Strict mutual exclusion between Fidelity FDIC* core sweeps and real brokered CDs
    fdic_sweeps = [
        ("FDIC99391", "FDIC INSURED DEPOSIT AT ASSOCIATED BK IRA NOT COVERED BY SIPC", "other"),
        ("FDIC99433", "FDIC INSURED DEPOSIT AT BNY MELLON IRA NOT COVERED BY SIPC", "other"),
        ("FDIC99367", "FDIC INSURED DEPOSIT AT CITIBANK IRA NOT COVERED BY SIPC", "other"),
        ("FDIC99458", "FDIC INSURED DEPOSIT AT US BANK IRA NOT COVERED BY SIPC", "other"),
        ("FDIC99417", "FDIC INSURED DEPOSIT AT CIBC BANK USA IRA NOT COVERED BY SIPC", "other"),
        ("FDIC99359", "FDIC INSURED DEPOSIT AT CITIBANK HSA NOT COVERED BY SIPC", "other"),
        ("FDIC99532", "FDIC INSURED DEPOSIT CITIZENS BK NA IRA NOT COVERD BY SIPC", "other"),
        ("SPAXX", "FIDELITY GOVERNMENT MONEY MARKET", "other"),
        ("FDRXX", "FIDELITY GOVERNMENT CASH RESERVES", "other"),
    ]
    for sym, desc, ht in fdic_sweeps:
      self.assertTrue(is_fdic_core_sweep(sym, desc, ht), f"Expected sweep: {sym}")
      self.assertFalse(is_brokered_cd(sym, desc, ht), f"FDIC sweep must NOT be CD: {sym}")
      self.assertFalse(is_cd_position(sym, desc, ht), f"is_cd_position must reject sweep: {sym}")
      self.assertTrue(is_trimmable_core_cash({"symbol": sym, "description": desc, "holdingType": ht, "isCoreCash": True}))

    real_cds = [
        ("69355NPP4", "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "other"),
        ("69355NPP4", "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US", "other"),
        ("46661FJ34", "JPMORGAN CHASE BK N A CD 4.70000% 08/21/2031", "bond"),
        ("06051X5V0", "BANK OF AMERICA NA CD 3.90000% 01/11/2027", "other"),
    ]
    for sym, desc, ht in real_cds:
      self.assertFalse(is_fdic_core_sweep(sym, desc, ht), f"CD must NOT be sweep: {sym}")
      self.assertTrue(is_brokered_cd(sym, desc, ht), f"Expected CD: {sym} / {desc}")
      self.assertTrue(is_cd_position(sym, desc, ht))
      self.assertFalse(is_trimmable_core_cash({"symbol": sym, "description": desc, "holdingType": ht, "assetClass": "Cash & Core", "isCoreCash": False}))

    self.assertEqual(
        estimate_cd_face_value({"symbol": "69355NPP4", "quantity": 1100000.0, "lastPrice": 0.9996, "currentValue": 1099560.0}),
        1100000.0,
    )
    self.assertEqual(
        estimate_cd_face_value({"symbol": "69355NPP4", "quantity": 5000.0, "lastPrice": 99.9428, "currentValue": 499714.0}),
        500000.0,
    )

    # 2. Live SnapTrade sync: Fidelity IRA with settled $1.1M CD + 5 un-debited FDIC* sweeps
    #    must reconcile cleanly against /balances/v2 net_value ($1,218,066.18) with zero double-count!
    class _MockFidelityCdClient:
      def list_authorizations(self, uid: str, usec: str) -> list[dict]:
        return [{"id": "c1", "brokerage": {"name": "Fidelity", "slug": "FIDELITY"}, "data_freshness": {"institution": "delayed", "snaptrade": "realtime"}}]

      def list_accounts(self, uid: str, usec: str) -> list[dict]:
        return [{
            "id": "st-ira-1", "connection_id": "c1", "institution_name": "Fidelity",
            "name": "SYNTHETIC IRA", "kind": "investment", "raw_type": "IRA",
            "institution_account_id": "IRA900001", "masked_account_number": "****0001",
            "net_value": {"amount": 1219172.39, "currency": "USD"},
            "sync_status": {"balances": "2026-12-30T18:41:23+00:00", "positions": "2026-12-30T18:41:23+00:00"},
        }]

      def get_account_balances(self, aid: str, uid: str, usec: str) -> dict:
        return {
            "net_value": {"amount": "1218066.18", "currency": "USD"},
            "cash": [{"currency": "USD", "amount": "1102166.36"}],
        }

      def get_account_positions(self, aid: str, uid: str, usec: str) -> list[dict]:
        return [
            {"instrument": {"symbol": "FDIC99391", "description": "FDIC INSURED DEPOSIT AT ASSOCIATED BK IRA NOT COVERED BY SIPC", "type": {"code": "other"}}, "units": 134369.92, "price": 1.0, "cost_basis": 1.0, "cash_equivalent": True},
            {"instrument": {"symbol": "FDIC99433", "description": "FDIC INSURED DEPOSIT AT BNY MELLON IRA NOT COVERED BY SIPC", "type": {"code": "other"}}, "units": 245000.0, "price": 1.0, "cost_basis": 1.0, "cash_equivalent": True},
            {"instrument": {"symbol": "FDIC99367", "description": "FDIC INSURED DEPOSIT AT CITIBANK IRA NOT COVERED BY SIPC", "type": {"code": "other"}}, "units": 245000.0, "price": 1.0, "cost_basis": 1.0, "cash_equivalent": True},
            {"instrument": {"symbol": "FDIC99458", "description": "FDIC INSURED DEPOSIT AT US BANK IRA NOT COVERED BY SIPC", "type": {"code": "other"}}, "units": 232796.44, "price": 1.0, "cost_basis": 1.0, "cash_equivalent": True},
            {"instrument": {"symbol": "FDIC99417", "description": "FDIC INSURED DEPOSIT AT CIBC BANK USA IRA NOT COVERED BY SIPC", "type": {"code": "other"}}, "units": 245000.0, "price": 1.0, "cost_basis": 1.0, "cash_equivalent": True},
            {"instrument": {"symbol": "ETHD", "description": "ProShares UltraShort Ether ETF", "type": {"code": "etf"}}, "units": 1161.055, "price": 49.81, "cost_basis": 51.0003},
            {"instrument": {"symbol": "TSLZ", "description": "T-Rex 2X Inverse Tesla ETF", "type": {"code": "etf"}}, "units": 7137.767, "price": 8.20, "cost_basis": 8.2799},
            {"instrument": {"symbol": "69355NPP4", "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "type": {"code": "other"}}, "units": 1100000.0, "price": 0.9996, "cost_basis": 1.0},
        ]

      def get_account_balance_history(self, aid: str, uid: str, usec: str) -> list[dict]:
        return [{"date": "2026-12-30", "total_value": "1219172.40"}]

      def get_account_orders(self, aid: str, uid: str, usec: str) -> list[dict]:
        return []

      def get_account_transactions(self, aid: str, uid: str, usec: str) -> list[dict]:
        return []

    parsed_live = fetch_and_normalize_snaptrade(_MockFidelityCdClient(), "u1", "s1", quote_fetcher=None)
    ira_acct = parsed_live["accounts"]["IRA900001"]
    self.assertAlmostEqual(ira_acct["currentValue"], 1218066.18, places=1)
    self.assertAlmostEqual(ira_acct["cashValue"], 2144.34, places=1)
    cd_live = next(p for p in parsed_live["positions"] if p["symbol"] == "69355NPP4")
    self.assertAlmostEqual(cd_live["currentValue"], 1099560.0, places=2)
    self.assertEqual(cd_live["totalGain"], 0.0)
    self.assertEqual(cd_live["dayGain"], 0.0)
    fdic_sum_live = sum(p["currentValue"] for p in parsed_live["positions"] if p["symbol"].startswith("FDIC"))
    self.assertAlmostEqual(fdic_sum_live, 2144.34, places=1)

    # Schwab-style Cash & Core CD must NEVER be trimmed; only liquid CASH is trimmed
    schwab_pos, sch_rec = reconcile_cd_positions_against_reported_total(
        [
            {"symbol": "69355NPP4", "description": "PNC BANK, NTNL AS 4.8%27CD FDIC INS DUE 12/31/27US", "quantity": 5000.0, "lastPrice": 99.9428, "currentValue": 499714.0, "costBasis": 499714.0, "assetClass": "Cash & Core", "isCoreCash": False},
            {"symbol": "CASH", "description": "Schwab Cash", "quantity": 500939.92, "lastPrice": 1.0, "currentValue": 500939.92, "costBasis": 500939.92, "assetClass": "Cash & Core", "isCoreCash": True},
        ],
        500653.92,
    )
    self.assertAlmostEqual(sch_rec["posValueSum"], 500653.92, places=2)
    self.assertEqual(next(p for p in schwab_pos if p["symbol"] == "69355NPP4")["currentValue"], 499714.0)
    self.assertAlmostEqual(next(p for p in schwab_pos if p["symbol"] == "CASH")["currentValue"], 939.92, places=2)

    # 3. Offline self-heal of an already-corrupted vault (2 accounts + 1-day spike + legitimate deposit control)
    v = empty_vault()
    v["accounts"] = {
        "IRA_A": {
            "id": "IRA_A", "name": "SYNTHETIC IRA A", "institution": "Fidelity",
            "type": "Traditional IRA", "taxBucket": "tax_deferred",
            "currentValue": 2312147.69, "cashValue": 1102166.36, "investedValue": 1209981.33,
            "costBasis": 2320040.51, "dayGain": 1095785.82, "totalGain": -7892.82,
            "asOf": "2026-12-31", "dayGainSource": "balance_history",
        },
        "IRA_LEGIT": {
            "id": "IRA_LEGIT", "name": "SYNTHETIC DEPOSIT IRA", "institution": "Fidelity",
            "type": "Traditional IRA", "taxBucket": "tax_deferred",
            "currentValue": 605000.0, "cashValue": 305000.0, "investedValue": 300000.0,
            "costBasis": 605000.0, "dayGain": 300000.0, "totalGain": 0.0,
            "asOf": "2026-12-31", "dayGainSource": "balance_history",
        },
    }
    v["positions"] = [
        {"accountId": "IRA_A", "symbol": "FDIC99391", "description": "FDIC INSURED DEPOSIT AT ASSOCIATED BK IRA NOT COVERED BY SIPC", "quantity": 134369.92, "lastPrice": 1.0, "currentValue": 134369.92, "costBasis": 134369.92, "assetClass": "Cash & Core", "isCoreCash": True, "dayGain": 0.0, "totalGain": 0.0},
        {"accountId": "IRA_A", "symbol": "FDIC99433", "description": "FDIC INSURED DEPOSIT AT BNY MELLON IRA NOT COVERED BY SIPC", "quantity": 245000.0, "lastPrice": 1.0, "currentValue": 245000.0, "costBasis": 245000.0, "assetClass": "Cash & Core", "isCoreCash": True, "dayGain": 0.0, "totalGain": 0.0},
        {"accountId": "IRA_A", "symbol": "FDIC99367", "description": "FDIC INSURED DEPOSIT AT CITIBANK IRA NOT COVERED BY SIPC", "quantity": 245000.0, "lastPrice": 1.0, "currentValue": 245000.0, "costBasis": 245000.0, "assetClass": "Cash & Core", "isCoreCash": True, "dayGain": 0.0, "totalGain": 0.0},
        {"accountId": "IRA_A", "symbol": "FDIC99458", "description": "FDIC INSURED DEPOSIT AT US BANK IRA NOT COVERED BY SIPC", "quantity": 232796.44, "lastPrice": 1.0, "currentValue": 232796.44, "costBasis": 232796.44, "assetClass": "Cash & Core", "isCoreCash": True, "dayGain": 0.0, "totalGain": 0.0},
        {"accountId": "IRA_A", "symbol": "FDIC99417", "description": "FDIC INSURED DEPOSIT AT CIBC BANK USA IRA NOT COVERED BY SIPC", "quantity": 245000.0, "lastPrice": 1.0, "currentValue": 245000.0, "costBasis": 245000.0, "assetClass": "Cash & Core", "isCoreCash": True, "dayGain": 0.0, "totalGain": 0.0},
        {"accountId": "IRA_A", "symbol": "ETHD", "description": "ProShares UltraShort Ether ETF", "quantity": 1161.055, "lastPrice": 44.755, "currentValue": 51963.02, "costBasis": 59214.15, "assetClass": "Crypto & Digital", "isCoreCash": False, "dayGain": -5869.13, "totalGain": -7251.13},
        {"accountId": "IRA_A", "symbol": "TSLZ", "description": "T-Rex 2X Inverse Tesla ETF", "quantity": 7137.767, "lastPrice": 8.19, "currentValue": 58458.31, "costBasis": 59100.0, "assetClass": "US Index & ETFs", "isCoreCash": False, "dayGain": -71.38, "totalGain": -641.69},
        {"accountId": "IRA_A", "symbol": "69355NPP4", "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "quantity": 1100000.0, "lastPrice": 0.9996, "currentValue": 1099560.0, "costBasis": 1099560.0, "assetClass": "Fixed Income", "isCoreCash": False, "dayGain": 0.0, "totalGain": 0.0},
        # Negative control account: already holds $300K CD + received real $300K rollover transfer_in!
        {"accountId": "IRA_LEGIT", "symbol": "FDIC99391", "description": "FDIC INSURED DEPOSIT AT ASSOCIATED BK IRA NOT COVERED BY SIPC", "quantity": 305000.0, "lastPrice": 1.0, "currentValue": 305000.0, "costBasis": 305000.0, "assetClass": "Cash & Core", "isCoreCash": True, "dayGain": 0.0, "totalGain": 0.0},
        {"accountId": "IRA_LEGIT", "symbol": "69355NPP4", "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "quantity": 300000.0, "lastPrice": 1.0, "currentValue": 300000.0, "costBasis": 300000.0, "assetClass": "Fixed Income", "isCoreCash": False, "dayGain": 0.0, "totalGain": 0.0},
    ]
    v["balanceHistory"] = [
        {"date": "2026-12-29", "accountId": "IRA_A", "balance": 1219172.41, "cash": 1100000.03, "invested": 119172.38, "source": "positions_csv"},
        {"date": "2026-12-30", "accountId": "IRA_A", "balance": 1216361.87, "cash": 1100000.03, "invested": 116361.84, "source": "snaptrade_api"},
        {"date": "2026-12-31", "accountId": "IRA_A", "balance": 2312147.69, "cash": 1102166.36, "invested": 1209981.33, "source": "snaptrade_api"},
        {"date": "2026-12-30", "accountId": "IRA_LEGIT", "balance": 305000.0, "cash": 5000.0, "invested": 300000.0, "source": "snaptrade_api"},
        {"date": "2026-12-31", "accountId": "IRA_LEGIT", "balance": 605000.0, "cash": 305000.0, "invested": 300000.0, "source": "snaptrade_api"},
    ]
    v["transactions"] = [
        {"id": "dep1", "date": "2026-12-31", "accountId": "IRA_LEGIT", "category": "transfer_in", "isSweep": False, "amount": 300000.0, "description": "ROLLOVER TRANSFER IN"},
    ]

    rep = repair_double_counted_cd_accounts(v)
    self.assertEqual(rep["accountsRepaired"], 1)
    self.assertAlmostEqual(v["accounts"]["IRA_A"]["currentValue"], 1212147.69, places=2)
    self.assertAlmostEqual(v["accounts"]["IRA_A"]["cashValue"], 2166.36, places=2)
    self.assertAlmostEqual(v["accounts"]["IRA_A"]["dayGain"], -4214.18, places=2)
    # Legitimate transfer_in account MUST remain untouched!
    self.assertAlmostEqual(v["accounts"]["IRA_LEGIT"]["currentValue"], 605000.0, places=2)
    self.assertAlmostEqual(v["accounts"]["IRA_LEGIT"]["cashValue"], 305000.0, places=2)
    # Idempotency check
    v_copy = copy.deepcopy(v)
    rep_again = repair_double_counted_cd_accounts(v_copy)
    self.assertEqual(rep_again["accountsRepaired"], 0)
    self.assertEqual(v_copy["accounts"]["IRA_A"]["currentValue"], v["accounts"]["IRA_A"]["currentValue"])

    # 4. Historical 1-day settlement spike repair (when Fidelity settles FDIC* the next day)
    v_hist = empty_vault()
    v_hist["accounts"]["IRA_H"] = {
        "id": "IRA_H", "name": "SYNTHETIC IRA H", "institution": "Fidelity",
        "type": "Traditional IRA", "taxBucket": "tax_deferred",
        "currentValue": 1215000.0, "cashValue": 2000.0, "investedValue": 1213000.0,
        "asOf": "2026-12-30",
    }
    v_hist["positions"] = [
        {"accountId": "IRA_H", "symbol": "69355NPP4", "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "quantity": 1100000.0, "lastPrice": 0.9996, "currentValue": 1099560.0, "costBasis": 1099560.0, "assetClass": "Fixed Income", "isCoreCash": False},
        {"accountId": "IRA_H", "symbol": "FDIC99391", "description": "FDIC INSURED DEPOSIT AT ASSOCIATED BK IRA NOT COVERED BY SIPC", "quantity": 2000.0, "lastPrice": 1.0, "currentValue": 2000.0, "costBasis": 2000.0, "assetClass": "Cash & Core", "isCoreCash": True},
    ]
    v_hist["balanceHistory"] = [
        {"date": "2026-12-28", "accountId": "IRA_H", "balance": 1216000.0, "cash": 1100000.0, "invested": 116000.0, "source": "snaptrade_api"},
        {"date": "2026-12-29", "accountId": "IRA_H", "balance": 2315000.0, "cash": 1102000.0, "invested": 1213000.0, "source": "snaptrade_api"},
        {"date": "2026-12-30", "accountId": "IRA_H", "balance": 1215000.0, "cash": 2000.0, "invested": 1213000.0, "source": "snaptrade_api"},
    ]
    rep_h = repair_snaptrade_vault_anomalies(v_hist)
    self.assertGreaterEqual(rep_h["balancePointsFixed"], 1)
    dec29_pt = next(b for b in v_hist["balanceHistory"] if b["date"] == "2026-12-29")
    self.assertAlmostEqual(dec29_pt["balance"], 1215000.0, places=2)
    self.assertAlmostEqual(dec29_pt["cash"], 2000.0, places=2)

    # 5. Fidelity Positions CSV: Day-0 CD + un-debited FDIC99391 + negative Pending Activity nets cleanly
    csv_cd = (
        "Account Number,Account Name,Symbol,Description,Quantity,Last Price,Last Price Change,Current Value,Today's Gain/Loss Dollar,Today's Gain/Loss Percent,Total Gain/Loss Dollar,Total Gain/Loss Percent,Percent Of Account,Cost Basis Total,Average Cost Basis,Type\n"
        'IRA900001,SYNTHETIC IRA,FDIC99391**,FDIC INSURED DEPOSIT AT ASSOCIATED BK IRA NOT COVERED BY SIPC,,,--,"$1,102,000.00",--,--,--,--,50.00%,--,--,Cash\n'
        'IRA900001,SYNTHETIC IRA,69355NPP4,PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027,1100000,$0.9996,$0.00,"$1,099,560.00",$0.00,0.00%,$0.00,0.00%,50.00%,"$1,099,560.00",$0.9996,Cash\n'
        'IRA900001,SYNTHETIC IRA,Pending Activity,,,,--,"-$1,100,000.00",--,--,--,--,--,--,--,\n'
    ).encode("utf-8")
    parsed_csv = parse_fidelity_file("Portfolio_Positions_Dec-31-2026.csv", csv_cd)
    self.assertAlmostEqual(parsed_csv["accounts"]["IRA900001"]["currentValue"], 1101560.0, places=2)
    self.assertAlmostEqual(next(p for p in parsed_csv["positions"] if p["symbol"] == "FDIC99391")["currentValue"], 2000.0, places=2)
    self.assertAlmostEqual(next(p for p in parsed_csv["positions"] if p["symbol"] == "69355NPP4")["currentValue"], 1099560.0, places=2)

  def test_65_fidelity_cd_and_fdic_sweep_backward_history_shift_and_overwrite_guard(self) -> None:
    """Regression: Fidelity CD buy + unmatched FDIC SWEEP_OUT backward-walk step shifts in
    SnapTrade /balanceHistory (+$2.2M / +$600k / +$300k) must be sanitized during live sync,
    self-healed offline (without touching pre-365-day clean dates), and blocked from
    overwriting clean historical vault points during merge."""
    import copy
    from py.fidelity_cd import sanitize_cd_and_fdic_sweep_balance_history
    from py.fidelity_parser import merge_parsed_into_vault
    from py.snaptrade_client import repair_snaptrade_vault_anomalies
    from py.state_schema import empty_vault

    # 1. Offline repair of an already-corrupted vault (IRA with CD + FDIC SWEEP_OUT, HSA with CD only)
    v = empty_vault()
    v["accounts"]["SYN_IRA"] = {
        "id": "SYN_IRA", "name": "SYNTHETIC IRA", "institution": "Fidelity",
        "type": "Traditional IRA", "taxBucket": "tax_deferred",
        "currentValue": 1217082.44, "cashValue": 2144.34, "investedValue": 1214938.10,
        "asOf": "2026-12-31",
    }
    v["accounts"]["SYN_HSA"] = {
        "id": "SYN_HSA", "name": "SYNTHETIC HSA", "institution": "Fidelity",
        "type": "HSA", "taxBucket": "hsa",
        "currentValue": 415849.13, "cashValue": 821.83, "investedValue": 415027.30,
        "asOf": "2026-12-31",
    }
    v["positions"] = [
        {"accountId": "SYN_IRA", "symbol": "69355NPP4", "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "quantity": 1100000.0, "lastPrice": 0.9996, "currentValue": 1099560.0, "costBasis": 1099560.0, "assetClass": "Fixed Income", "isCoreCash": False},
        {"accountId": "SYN_IRA", "symbol": "FDIC99391", "description": "FDIC INSURED DEPOSIT AT ASSOCIATED BK IRA NOT COVERED BY SIPC", "quantity": 2144.34, "lastPrice": 1.0, "currentValue": 2144.34, "costBasis": 2144.34, "assetClass": "Cash & Core", "isCoreCash": True},
        {"accountId": "SYN_HSA", "symbol": "69355NPP4", "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "quantity": 300000.0, "lastPrice": 0.9996, "currentValue": 299880.0, "costBasis": 299880.0, "assetClass": "Fixed Income", "isCoreCash": False},
        {"accountId": "SYN_HSA", "symbol": "FDRXX", "description": "FIDELITY GOVERNMENT CASH RESERVES", "quantity": 821.83, "lastPrice": 1.0, "currentValue": 821.83, "costBasis": 821.83, "assetClass": "Cash & Core", "isCoreCash": True},
    ]
    v["transactions"] = [
        {"id": "ira_cd", "date": "2026-12-30", "accountId": "SYN_IRA", "accountTypeFlag": "SnapTrade", "action": "BUY: YOU BOUGHT FACT SHEET TO FOLLOW PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "category": "trade_buy", "isSweep": False, "symbol": "69355NPP4", "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "quantity": 1100000.0, "price": 1.0, "amount": -1100000.0, "parQuoted": True},
        {"id": "ira_sw1", "date": "2026-12-30", "accountId": "SYN_IRA", "accountTypeFlag": "SnapTrade", "action": "SWEEP_OUT: PURCHASE INTO CORE ACCOUNT FDIC INSURED DEPOSIT", "category": "other", "isSweep": True, "symbol": "FDIC99433", "description": "PURCHASE INTO CORE ACCOUNT FDIC INSURED DEPOSIT", "quantity": 245000.0, "price": 1.0, "amount": -245000.0},
        {"id": "ira_sw2", "date": "2026-12-30", "accountId": "SYN_IRA", "accountTypeFlag": "SnapTrade", "action": "SWEEP_OUT: PURCHASE INTO CORE ACCOUNT FDIC INSURED DEPOSIT", "category": "other", "isSweep": True, "symbol": "FDIC99367", "description": "PURCHASE INTO CORE ACCOUNT FDIC INSURED DEPOSIT", "quantity": 857110.32, "price": 1.0, "amount": -857110.32},
        {"id": "hsa_cd", "date": "2026-12-30", "accountId": "SYN_HSA", "accountTypeFlag": "SnapTrade", "action": "BUY: YOU BOUGHT FACT SHEET TO FOLLOW PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "category": "trade_buy", "isSweep": False, "symbol": "69355NPP4", "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027", "quantity": 300000.0, "price": 1.0, "amount": -300000.0, "parQuoted": True},
        {"id": "hsa_sw", "date": "2026-12-30", "accountId": "SYN_HSA", "accountTypeFlag": "SnapTrade", "action": "BUY: PURCHASE INTO CORE ACCOUNT FIDELITY GOVT", "category": "sweep_buy", "isSweep": True, "symbol": "FDRXX", "description": "PURCHASE INTO CORE ACCOUNT FIDELITY GOVT", "quantity": 300806.26, "price": 1.0, "amount": -300806.26},
    ]
    ira_shift = 2202110.32
    hsa_shift = 300000.00
    v["balanceHistory"] = [
        # Pre-365-day clean points (MUST NOT be touched!)
        {"date": "2025-12-30", "accountId": "SYN_IRA", "balance": 317426.96, "source": "snaptrade_api"},
        {"date": "2025-12-30", "accountId": "SYN_HSA", "balance": 97463.04, "source": "snaptrade_api"},
        # Shifted 365-day raw /balanceHistory points (incl. a point with parAdjusted=True from prior CD)
        {"date": "2025-12-31", "accountId": "SYN_IRA", "balance": round(326511.67 + ira_shift, 2), "source": "snaptrade_api"},
        {"date": "2026-06-01", "accountId": "SYN_IRA", "balance": round(830834.27 + ira_shift, 2), "source": "snaptrade_api", "parAdjusted": True},
        {"date": "2026-12-20", "accountId": "SYN_IRA", "balance": round(1021249.85 + ira_shift, 2), "source": "snaptrade_api", "parAdjusted": True},
        {"date": "2026-12-21", "accountId": "SYN_IRA", "balance": 1027572.40, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-24", "accountId": "SYN_IRA", "balance": round(1182038.98 + ira_shift, 2), "source": "snaptrade_api"},
        {"date": "2026-12-25", "accountId": "SYN_IRA", "balance": round(1182038.98 + ira_shift, 2), "source": "snaptrade_api"},
        {"date": "2026-12-26", "accountId": "SYN_IRA", "balance": 1180180.64, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-30", "accountId": "SYN_IRA", "balance": 1218066.18, "cash": 2144.34, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-31", "accountId": "SYN_IRA", "balance": 1217082.44, "cash": 2144.34, "source": "snaptrade_api"},
        # HSA shifted points
        {"date": "2025-12-31", "accountId": "SYN_HSA", "balance": round(100624.65 + hsa_shift, 2), "source": "snaptrade_api"},
        {"date": "2026-12-20", "accountId": "SYN_HSA", "balance": round(340286.51 + hsa_shift, 2), "source": "snaptrade_api", "parAdjusted": True},
        {"date": "2026-12-21", "accountId": "SYN_HSA", "balance": 339843.87, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-24", "accountId": "SYN_HSA", "balance": round(401409.49 + hsa_shift, 2), "source": "snaptrade_api"},
        {"date": "2026-12-25", "accountId": "SYN_HSA", "balance": round(401409.49 + hsa_shift, 2), "source": "snaptrade_api"},
        {"date": "2026-12-26", "accountId": "SYN_HSA", "balance": 395569.42, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-30", "accountId": "SYN_HSA", "balance": 416827.01, "cash": 821.83, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-31", "accountId": "SYN_HSA", "balance": 415849.13, "cash": 821.83, "source": "snaptrade_api"},
    ]

    rep = repair_snaptrade_vault_anomalies(v)
    self.assertEqual(rep["balancePointsFixed"], 9)  # 5 IRA + 4 HSA shifted raw points
    ira_bh = {b["date"]: b["balance"] for b in v["balanceHistory"] if b["accountId"] == "SYN_IRA"}
    hsa_bh = {b["date"]: b["balance"] for b in v["balanceHistory"] if b["accountId"] == "SYN_HSA"}
    self.assertAlmostEqual(ira_bh["2025-12-30"], 317426.96, places=2)
    self.assertAlmostEqual(ira_bh["2025-12-31"], 326511.67, places=2)
    self.assertAlmostEqual(ira_bh["2026-06-01"], 830834.27, places=2)
    self.assertAlmostEqual(ira_bh["2026-12-20"], 1021249.85, places=2)
    self.assertAlmostEqual(ira_bh["2026-12-24"], 1182038.98, places=2)
    self.assertAlmostEqual(hsa_bh["2025-12-30"], 97463.04, places=2)
    self.assertAlmostEqual(hsa_bh["2025-12-31"], 100624.65, places=2)
    self.assertAlmostEqual(hsa_bh["2026-12-20"], 340286.51, places=2)
    self.assertAlmostEqual(hsa_bh["2026-12-24"], 401409.49, places=2)
    # SWEEP_OUT transactions upgraded from other -> sweep_buy
    self.assertEqual(next(t for t in v["transactions"] if t["id"] == "ira_sw1")["category"], "sweep_buy")
    # 100% idempotent on repeat run
    rep2 = repair_snaptrade_vault_anomalies(v)
    self.assertEqual(rep2["balancePointsFixed"], 0)

    # 2. Live sync sanitizer (`raw_window_only=True`) and zero false positives when already clean
    clean_pts = [
        {"date": "2026-01-01", "accountId": "SYN_HSA", "balance": 100624.65, "source": "snaptrade_api"},
        {"date": "2026-12-29", "accountId": "SYN_HSA", "balance": 418928.83, "source": "snaptrade_api"},
        {"date": "2026-12-30", "accountId": "SYN_HSA", "balance": 416827.01, "source": "snaptrade_api"},
        {"date": "2026-12-31", "accountId": "SYN_HSA", "balance": 415849.13, "cash": 821.83, "source": "snaptrade_api"},
    ]
    hsa_txs = [t for t in v["transactions"] if t["accountId"] == "SYN_HSA"]
    hsa_pos = [p for p in v["positions"] if p["accountId"] == "SYN_HSA"]
    self.assertEqual(
        sanitize_cd_and_fdic_sweep_balance_history(clean_pts, hsa_txs, hsa_pos, raw_window_only=True),
        0,
    )
    self.assertAlmostEqual(clean_pts[0]["balance"], 100624.65, places=2)

    # 3. Structural overwrite guard in merge_parsed_into_vault blocks shifted raw /balanceHistory
    #    overwriting clean history, while still allowing a clean series to heal a corrupted vault!
    v_guard = empty_vault()
    v_guard["accounts"]["G_IRA"] = {
        "id": "G_IRA", "name": "GUARD IRA", "institution": "Fidelity",
        "type": "Traditional IRA", "taxBucket": "tax_deferred",
        "currentValue": 438000.0, "cashValue": 800.0, "investedValue": 437200.0,
        "asOf": "2026-12-30",
    }
    base_dates = [f"2026-11-{day:02d}" for day in range(1, 16)]
    v_guard["balanceHistory"] = [
        {"date": d, "accountId": "G_IRA", "balance": 350000.0 + idx * 5000.0, "source": "snaptrade_api"}
        for idx, d in enumerate(base_dates)
    ] + [
        {"date": "2026-12-30", "accountId": "G_IRA", "balance": 438000.0, "cash": 800.0, "source": "snaptrade_api", "eodSnapshot": True},
    ]
    corrupted_incoming = {
        "kind": "snaptrade_api",
        "asOf": "2026-12-31",
        "accounts": {"G_IRA": dict(v_guard["accounts"]["G_IRA"], asOf="2026-12-31", currentValue=436900.0)},
        "positions": [],
        "transactions": [],
        "orders": [],
        "balanceHistory": [
            {"date": d, "accountId": "G_IRA", "balance": 350000.0 + idx * 5000.0 + 600000.0, "source": "snaptrade_api"}
            for idx, d in enumerate(base_dates)
        ] + [
            {"date": "2026-12-31", "accountId": "G_IRA", "balance": 436900.0, "cash": 800.0, "source": "snaptrade_api"},
        ],
    }
    merge_parsed_into_vault(v_guard, corrupted_incoming)
    g_bh = {b["date"]: b["balance"] for b in v_guard["balanceHistory"] if b["accountId"] == "G_IRA"}
    self.assertAlmostEqual(g_bh["2026-11-01"], 350000.0, places=2)
    self.assertAlmostEqual(g_bh["2026-11-15"], 420000.0, places=2)
    self.assertAlmostEqual(g_bh["2026-12-31"], 436900.0, places=2)

    # Reverse test: if vault WAS shifted and incoming IS clean, merge_parsed_into_vault allows healing!
    v_corrupt = copy.deepcopy(v_guard)
    for b in v_corrupt["balanceHistory"]:
      if b["date"] in base_dates:
        b["balance"] += 600000.0
    clean_incoming = copy.deepcopy(corrupted_incoming)
    for b in clean_incoming["balanceHistory"]:
      if b["date"] in base_dates:
        b["balance"] -= 600000.0
    merge_parsed_into_vault(v_corrupt, clean_incoming)
    gc_bh = {b["date"]: b["balance"] for b in v_corrupt["balanceHistory"] if b["accountId"] == "G_IRA"}
    self.assertAlmostEqual(gc_bh["2026-11-01"], 350000.0, places=2)
    self.assertAlmostEqual(gc_bh["2026-11-15"], 420000.0, places=2)

  def test_66_github_sync_fresh_install_demo_safety_and_pull_override(self) -> None:
    """Verify freshly installed device (demo data + local defaults) NEVER writes back to
    or corrupts GitHub data, refuses uploading demo data to an empty repo, holds off on
    auto-push until initial sync, and supports explicit `mode='pull_override'` overriding
    ALL local data, settings, and provider configs read-only from GitHub."""
    import base64
    import hashlib
    from urllib.parse import urlparse
    from py.gdrive_sync import encrypt_sync_payload
    from py.github_sync import GitHubContentsClient, GitHubSyncError, GitHubSyncManager
    from py.server import VaultStore
    from py.state_schema import empty_vault

    gh_v = empty_vault()
    gh_v["updatedAt"] = "2026-12-30T18:00:00Z"
    gh_v["accounts"]["GH_REAL"] = {
        "id": "GH_REAL", "name": "Authoritative GitHub IRA", "institution": "Fidelity",
        "type": "Traditional IRA", "taxBucket": "tax_deferred",
        "currentValue": 880000.0, "cashValue": 80000.0, "investedValue": 800000.0,
        "asOf": "2026-12-30",
    }
    gh_v["balanceHistory"] = [
        {"date": "2026-12-30", "accountId": "GH_REAL", "balance": 880000.0, "cash": 80000.0, "source": "snaptrade_api"},
    ]
    gh_v["settings"]["theme"] = "dark"
    gh_v["settings"]["language"] = "zh"
    gh_v["settings"]["defaultTimeframe"] = "YTD"
    gh_v["settings"]["retirementPlan"] = {"preRetireReturn": 12.5, "postRetireReturn": 7.5}
    gh_v["settings"]["holdingClassOverrides"] = {"VOO": "US Index & ETFs"}
    gh_cfgs = {
        "snaptrade": {"clientId": "gh_st_cid", "consumerKey": "gh_st_sec", "updatedAt": "2026-12-30T17:00:00Z"},
    }
    enc_gh = encrypt_sync_payload(
        {"format": "mynetworth_github_sync_v1", "vault": gh_v, "configs": gh_cfgs},
        "gh-override-pass",
        kdf_iterations=10_000,
    )
    orig_sha = hashlib.sha1(enc_gh).hexdigest()
    files_db: dict[str, dict[str, object]] = {
        "mynetworth_vault.enc": {"sha": orig_sha, "bytes": enc_gh},
    }
    put_calls: list[str] = []

    def _mock_gh(method: str, url: str, *, headers=None, body=None, timeout=30.0):
      p = urlparse(url).path
      if p == "/user":
        return (200, {}, b'{"login":"alice"}')
      if p == "/repos/alice/priv-vault" and method == "GET":
        return (200, {}, b'{"full_name":"alice/priv-vault","private":true,"default_branch":"main"}')
      if p.startswith("/repos/alice/priv-vault/contents/"):
        fp = p.split("/contents/", 1)[1]
        if method == "GET":
          f = files_db.get(fp)
          if not f:
            return (404, {}, b'{"message":"Not Found"}')
          return (200, {}, json.dumps({
              "type": "file", "sha": f["sha"], "size": len(f["bytes"]),
              "encoding": "base64", "content": base64.b64encode(f["bytes"]).decode("ascii"),
          }).encode("utf-8"))
        if method == "PUT":
          put_calls.append(fp)
          return (200, {}, json.dumps({"content": {"sha": "bad_overwrite", "size": 10}, "commit": {"sha": "c_bad"}}).encode("utf-8"))
      return (404, {}, b"{}")

    class _FakeCfgMgr:
      def __init__(self, initial: dict | None = None) -> None:
        self.cfg = dict(initial) if initial else {}

      def export_raw_config(self) -> dict | None:
        return dict(self.cfg) if self.cfg else None

      def import_raw_config(self, raw: dict) -> dict:
        self.cfg = dict(raw)
        return self.cfg

    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      # 1. Fresh Android install with demo vault (isDemo=True) + modified local defaults
      demo_v = empty_vault()
      demo_v["isDemo"] = True
      demo_v["updatedAt"] = "2026-12-31T20:00:00Z"  # NEWER timestamp than GitHub!
      demo_v["accounts"]["DEMO_1"] = {
          "id": "DEMO_1", "name": "Demo Brokerage", "institution": "Fidelity",
          "type": "Brokerage", "taxBucket": "taxable", "currentValue": 999999.0, "asOf": "2026-12-31",
      }
      demo_v["settings"]["theme"] = "light"
      demo_v["settings"]["language"] = "en"
      demo_v["settings"]["defaultTimeframe"] = "1M"
      (p / "fresh_vault.json").write_text(json.dumps(demo_v), encoding="utf-8")

      store_fresh = VaultStore(p / "fresh_vault.json")
      st_fresh = _FakeCfgMgr()
      mgr_fresh = GitHubSyncManager(
          config_path=p / "fresh_gh.json",
          vault_store=store_fresh,
          backup_dir=p / "fresh_bak",
          client=GitHubContentsClient(http_requester=_mock_gh),
          config_providers={"snaptrade": st_fresh},
          kdf_iterations=10_000,
          android_mode=True,
      )
      cfg_st = mgr_fresh.configure(
          repo="alice/priv-vault", token="ghp_tok", passphrase="gh-override-pass", sync_configs=True,
      )
      self.assertTrue(cfg_st["ready"] and cfg_st["remoteExists"] and cfg_st["localIsEmptyOrDemo"])
      # Auto-push debounce MUST NOT fire before first explicit sync choice!
      mgr_fresh.notify_local_change()
      self.assertIsNone(mgr_fresh._debounce_timer)

      # Even normal mode="merge" on a fresh/demo install must adopt GitHub verbatim with ZERO PUTs!
      summ, _ = mgr_fresh.sync_now(force=True, mode="merge")
      self.assertFalse(summ["uploaded"])
      self.assertEqual(len(put_calls), 0, f"Fresh install unexpectedly pushed to GitHub: {put_calls}")
      self.assertEqual(files_db["mynetworth_vault.enc"]["sha"], orig_sha)
      _, adopted = store_fresh.snapshot()
      self.assertFalse(adopted.get("isDemo"))
      self.assertEqual(set(adopted["accounts"].keys()), {"GH_REAL"})
      self.assertEqual(adopted["settings"]["theme"], "dark")
      self.assertEqual(adopted["settings"]["language"], "zh")
      self.assertEqual(adopted["settings"]["defaultTimeframe"], "YTD")
      self.assertEqual(adopted["settings"]["retirementPlan"]["preRetireReturn"], 12.5)
      self.assertEqual(st_fresh.cfg.get("clientId"), "gh_st_cid")

      # 2. Device with REAL conflicting local data, NEWER local settings, and STALE local SnapTrade config
      #    choosing explicit `mode="pull_override"` ("Use GitHub Data (Override Local)")!
      dirty_v = empty_vault()
      dirty_v["updatedAt"] = "2026-12-31T21:00:00Z"  # Newer than GitHub!
      dirty_v["accounts"]["LOC_EXTRA"] = {
          "id": "LOC_EXTRA", "name": "Unwanted Local Account", "institution": "Citi",
          "type": "Checking", "taxBucket": "cash", "currentValue": 55555.0, "asOf": "2026-12-31",
      }
      dirty_v["settings"]["theme"] = "light"
      dirty_v["settings"]["language"] = "en"
      dirty_v["settings"]["defaultTimeframe"] = "3M"
      dirty_v["settings"]["retirementPlan"] = {"preRetireReturn": 4.0, "postRetireReturn": 3.0}
      dirty_v["settings"]["watchDownloads"] = True  # Device-local watcher stays local
      (p / "dirty_vault.json").write_text(json.dumps(dirty_v), encoding="utf-8")

      store_dirty = VaultStore(p / "dirty_vault.json")
      st_dirty = _FakeCfgMgr({"clientId": "old_local_cid", "consumerKey": "old_local_sec", "updatedAt": "2026-12-31T21:00:00Z"})
      mgr_dirty = GitHubSyncManager(
          config_path=p / "dirty_gh.json",
          vault_store=store_dirty,
          backup_dir=p / "dirty_bak",
          client=GitHubContentsClient(http_requester=_mock_gh),
          config_providers={"snaptrade": st_dirty},
          kdf_iterations=10_000,
      )
      cfg_dirty = mgr_dirty.configure(
          repo="alice/priv-vault", token="ghp_tok", passphrase="gh-override-pass", sync_configs=True,
      )
      self.assertTrue(cfg_dirty["remoteExists"] and not cfg_dirty["localIsEmptyOrDemo"])

      ov_summ, _ = mgr_dirty.sync_now(force=True, mode="pull_override")
      self.assertEqual(ov_summ["action"], "pulled_override")
      self.assertEqual(ov_summ["trigger"], "manual")
      self.assertEqual(mgr_dirty.public_status()["lastTrigger"], "manual")
      self.assertFalse(ov_summ["uploaded"])
      self.assertEqual(len(put_calls), 0, "pull_override MUST NEVER write to GitHub!")
      # Pre-override local safety backup saved!
      self.assertGreaterEqual(len(list((p / "dirty_bak").glob("pre_github_sync_*.json"))), 1)
      _, overridden = store_dirty.snapshot()
      self.assertEqual(set(overridden["accounts"].keys()), {"GH_REAL"})
      self.assertNotIn("LOC_EXTRA", overridden["accounts"])
      self.assertEqual(overridden["settings"]["theme"], "dark")
      self.assertEqual(overridden["settings"]["language"], "zh")
      self.assertEqual(overridden["settings"]["defaultTimeframe"], "YTD")
      self.assertEqual(overridden["settings"]["retirementPlan"]["preRetireReturn"], 12.5)
      self.assertTrue(overridden["settings"]["watchDownloads"])
      # Even though local SnapTrade config had a NEWER timestamp, pull_override replaced it from GitHub!
      self.assertEqual(st_dirty.cfg.get("clientId"), "gh_st_cid")

      # 2b. Edit-triggered background sync (`notify_local_change`) tags trigger="local_change" (silent UX!)
      mgr_dirty._debounce_sec = 0.05
      store_dirty.replace_or_update({"settings": {"defaultTimeframe": "1Y"}})  # bumps rev -> change exists
      mgr_dirty.notify_local_change()
      deadline_lc = time.time() + 4.0
      while time.time() < deadline_lc:
        st_lc = mgr_dirty.public_status()
        if st_lc.get("lastTrigger") == "local_change" and not st_lc.get("syncing"):
          break
        time.sleep(0.04)
      st_lc = mgr_dirty.public_status()
      self.assertEqual(st_lc["lastTrigger"], "local_change", st_lc)
      self.assertEqual((st_lc.get("lastSummary") or {}).get("trigger"), "local_change", st_lc)
      # Fast-path auto sync also tags trigger="auto"
      auto_summ, _ = mgr_dirty.sync_now(force=False, trigger="auto")
      self.assertEqual(auto_summ["trigger"], "auto")
      self.assertEqual(mgr_dirty.public_status()["lastTrigger"], "auto")

      # 3. Demo vault + empty GitHub repo MUST refuse uploading demo data!
      put_calls.clear()
      files_db.clear()
      (p / "demo_only.json").write_text(json.dumps(demo_v), encoding="utf-8")
      store_demo = VaultStore(p / "demo_only.json")
      mgr_demo = GitHubSyncManager(
          config_path=p / "demo_gh.json",
          vault_store=store_demo,
          client=GitHubContentsClient(http_requester=_mock_gh),
          kdf_iterations=10_000,
      )
      mgr_demo.configure(repo="alice/priv-vault", token="ghp_tok", passphrase="gh-override-pass")
      with self.assertRaises(GitHubSyncError):
        mgr_demo.sync_now(force=True, mode="merge")
      self.assertEqual(len(put_calls), 0)
      self.assertEqual(len(files_db), 0)

  def test_67_spending_anomaly_statuses_and_trusted_merchants_persistence_and_sync(self) -> None:
    """Verify spendingAnomalyStatuses & spendingTrustedMerchants sanitize, persist via /api/vault, and merge conflict-free across devices."""
    import copy
    from py.gdrive_sync import merge_vaults_for_sync, record_settings_mutation
    from py.state_schema import empty_vault, sanitize_spending_category_settings

    # 1. Sanitization rules
    s: dict[str, object] = {
        "spendingAnomalyStatuses": {
            "tx-1": "CONFIRMED_ANOMALY",
            "tx-2": "safe",
            "tx-3": "resolved",
            "tx-bad": "not_a_valid_status",
            "": "safe",
        },
        "spendingTrustedMerchants": {
            "  ACME   Cloud  ": "trusted",
            "x": "trusted",  # too short (<2 chars)
            "valid_shop": "",  # empty value ignored
        },
    }
    sanitize_spending_category_settings(s)
    self.assertEqual(
        s["spendingAnomalyStatuses"],
        {"tx-1": "confirmed_anomaly", "tx-2": "safe", "tx-3": "resolved"},
    )
    self.assertEqual(s["spendingTrustedMerchants"], {"acme cloud": "trusted"})

    # 2. HTTP /api/vault persistence
    with tempfile.TemporaryDirectory() as td:
      p = Path(td)
      srv = create_server(
          host="127.0.0.1", port=0, html_path=p / "index.html",
          vault_path=p / "vault.json", imports_dir=p / "imp", archive_dir=p / "arch",
          snaptrade_config_path=p / "st.json", plaid_config_path=p / "pl.json",
          ai_config_path=p / "ai.json", gdrive_config_path=p / "gd.json",
          wifi_config_path=p / "wf.json", wifi_enable_discovery_socket=False,
          github_config_path=p / "gh.json", quote_fetcher=None,
      )
      threading.Thread(target=srv.serve_forever, daemon=True).start()
      try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        req = urllib.request.Request(
            f"{base}/api/vault",
            data=json.dumps({
                "settingsOnly": True,
                "settings": {
                    "spendingAnomalyStatuses": {"tx-unk-1": "confirmed_anomaly", "tx-dup-2": "safe"},
                    "spendingTrustedMerchants": {"trusted boutique": "trusted"},
                },
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
          body = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(body.get("ok"))
        disk = json.loads((p / "vault.json").read_text(encoding="utf-8"))
        self.assertEqual(
            disk["settings"]["spendingAnomalyStatuses"],
            {"tx-unk-1": "confirmed_anomaly", "tx-dup-2": "safe"},
        )
        self.assertEqual(disk["settings"]["spendingTrustedMerchants"], {"trusted boutique": "trusted"})
      finally:
        srv.shutdown()
        srv.server_close()

    # 3. Conflict-free multi-device merge + delete tombstones
    loc = empty_vault()
    rem = empty_vault()
    loc["accounts"]["A1"] = {"id": "A1", "name": "Card", "institution": "Citi", "type": "Credit Card", "taxBucket": "liability", "currentValue": -100.0, "asOf": "2026-12-30"}
    rem["accounts"]["A1"] = dict(loc["accounts"]["A1"])
    old_ls = copy.deepcopy(loc["settings"])
    loc["settings"]["spendingAnomalyStatuses"] = {"tx-a": "confirmed_anomaly", "tx-shared": "safe"}
    loc["settings"]["spendingTrustedMerchants"] = {"shop alpha": "trusted"}
    record_settings_mutation(loc, old_ls, loc["settings"], now_iso="2026-12-30T10:00:00Z")

    old_rs = copy.deepcopy(rem["settings"])
    rem["settings"]["spendingAnomalyStatuses"] = {"tx-b": "resolved", "tx-shared": "confirmed_anomaly"}
    rem["settings"]["spendingTrustedMerchants"] = {"shop beta": "trusted"}
    record_settings_mutation(rem, old_rs, rem["settings"], now_iso="2026-12-30T11:00:00Z")

    merged, _ = merge_vaults_for_sync(loc, rem, device_id="dev_loc")
    self.assertEqual(
        merged["settings"]["spendingAnomalyStatuses"],
        {"tx-a": "confirmed_anomaly", "tx-b": "resolved", "tx-shared": "confirmed_anomaly"},
    )
    self.assertEqual(
        merged["settings"]["spendingTrustedMerchants"],
        {"shop alpha": "trusted", "shop beta": "trusted"},
    )

    # Delete tombstone on remote at T=12:00 removes "tx-a" and "shop alpha" on merge!
    rem2 = copy.deepcopy(merged)
    old_r2 = copy.deepcopy(rem2["settings"])
    rem2["settings"]["spendingAnomalyStatuses"].pop("tx-a", None)
    rem2["settings"]["spendingTrustedMerchants"].pop("shop alpha", None)
    record_settings_mutation(rem2, old_r2, rem2["settings"], now_iso="2026-12-30T12:00:00Z")
    merged2, _ = merge_vaults_for_sync(merged, rem2, device_id="dev_loc")
    self.assertNotIn("tx-a", merged2["settings"]["spendingAnomalyStatuses"])
    self.assertNotIn("shop alpha", merged2["settings"]["spendingTrustedMerchants"])
    self.assertEqual(merged2["settings"]["spendingTrustedMerchants"], {"shop beta": "trusted"})

  def test_68_fidelity_cd_t1_sweep_in_single_day_dip_rollback_and_sync_regression(self) -> None:
    """Regression: T+1 FDIC SWEEP_IN single-day dip must NEVER over-shift earlier clean days,
    previously over-applied negative shifts must self-heal cleanly without touching valid CD shifts,
    multi-device sync must never re-infect healed curves, and structural merge guard blocks shifted feeds."""
    import copy
    import datetime as dt
    from py.fidelity_cd import sanitize_cd_and_fdic_sweep_balance_history
    from py.fidelity_parser import merge_parsed_into_vault
    from py.gdrive_sync import merge_vaults_for_sync
    from py.snaptrade_client import repair_snaptrade_vault_anomalies
    from py.state_schema import empty_vault

    cd_pos = [{
        "accountId": "IRA_J", "symbol": "69355NPP4",
        "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027",
        "assetClass": "Fixed Income", "isCoreCash": False,
        "quantity": 1_100_000.0, "lastPrice": 0.9995, "currentValue": 1_099_450.0, "costBasis": 1_099_450.0,
    }]
    txs_settled = [
        {"id": "cd_buy", "date": "2026-12-30", "accountId": "IRA_J", "symbol": "69355NPP4",
         "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027",
         "action": "BUY: YOU BOUGHT FACT SHEET TO FOLLOW PNC BANK CD",
         "category": "trade_buy", "amount": -1_100_000.0, "isSweep": False},
        {"id": "sw_out", "date": "2026-12-30", "accountId": "IRA_J", "symbol": "FDIC99367",
         "description": "FDIC INSURED DEPOSIT AT CITIBANK IRA",
         "action": "SWEEP_OUT: PURCHASE INTO CORE ACCOUNT FDIC INSURED DEPOSIT",
         "category": "sweep_buy", "amount": -1_102_110.32, "isSweep": True},
        {"id": "sw_in", "date": "2026-12-31", "accountId": "IRA_J", "symbol": "FDIC99367",
         "description": "FDIC INSURED DEPOSIT AT CITIBANK IRA",
         "action": "SWEEP_IN: REDEMPTION FROM CORE ACCOUNT FDIC INSURED DEPOSIT",
         "category": "sweep_sell", "amount": 1_100_000.0, "isSweep": True},
        {"id": "sw_int", "date": "2026-12-31", "accountId": "IRA_J", "symbol": "FDIC99367",
         "description": "FDIC INSURED DEPOSIT AT CITIBANK IRA",
         "action": "SWEEP_OUT: PURCHASE INTO CORE ACCOUNT FDIC INSURED DEPOSIT",
         "category": "sweep_buy", "amount": -62.80, "isSweep": True},
    ]

    # --- 1. Fresh SnapTrade raw_window_only=True with 1-day T+1 SWEEP_IN dip on 2026-12-30 ---
    # 2026-12-01..2026-12-29 are ALREADY CLEAN ($1.02M..$1.22M); ONLY 2026-12-30 dipped by -$1,099,937.20!
    bh_b1: list[dict[str, object]] = []
    d0 = dt.date(2026, 12, 1)
    for off in range(29):  # Dec 1 .. Dec 29
      di = (d0 + dt.timedelta(days=off)).isoformat()
      bh_b1.append({"date": di, "accountId": "IRA_J", "balance": round(1_020_000.0 + off * 7000.0, 2), "source": "snaptrade_api"})
    bh_b1.append({"date": "2026-12-30", "accountId": "IRA_J", "balance": round(1_218_066.18 - 1_099_937.20, 2), "source": "snaptrade_api"})
    bh_b1.append({"date": "2026-12-31", "accountId": "IRA_J", "balance": 1_215_356.24, "cash": 2144.34, "source": "snaptrade_api"})
    bh_b1.append({"date": "2027-01-01", "accountId": "IRA_J", "balance": 1_215_331.06, "cash": 2229.16, "source": "snaptrade_api"})

    fixed_b1 = sanitize_cd_and_fdic_sweep_balance_history(bh_b1, txs_settled, cd_pos, raw_window_only=True)
    self.assertEqual(fixed_b1, 1, "Only the single dipped day (2026-12-30) should be adjusted!")
    by_d_b1 = {p["date"]: p for p in bh_b1}
    self.assertAlmostEqual(float(by_d_b1["2026-12-30"]["balance"]), 1_218_066.18, places=2)
    self.assertEqual(by_d_b1["2026-12-30"].get("cdSweepShiftVersion"), 2)
    # Earlier clean days MUST stay untouched (NEVER inflated by +$1.1M!)
    self.assertAlmostEqual(float(by_d_b1["2026-12-01"]["balance"]), 1_020_000.0, places=2)
    self.assertAlmostEqual(float(by_d_b1["2026-12-20"]["balance"]), 1_153_000.0, places=2)
    self.assertAlmostEqual(float(by_d_b1["2026-12-29"]["balance"]), 1_216_000.0, places=2)
    self.assertIsNone(by_d_b1["2026-12-20"].get("cdSweepShiftApplied"))

    # --- 2. Compound two-step raw_window_only=True (Dec 30 dipped -$1.1M AND Dec 1..29 shifted +$1.1M) ---
    bh_b2: list[dict[str, object]] = []
    for off in range(29):
      di = (d0 + dt.timedelta(days=off)).isoformat()
      bh_b2.append({"date": di, "accountId": "IRA_J", "balance": round(1_020_000.0 + off * 7000.0 + 1_100_000.0, 2), "source": "snaptrade_api"})
    bh_b2.append({"date": "2026-12-30", "accountId": "IRA_J", "balance": round(1_218_066.18 - 1_099_937.20, 2), "source": "snaptrade_api"})
    bh_b2.append({"date": "2026-12-31", "accountId": "IRA_J", "balance": 1_215_356.24, "cash": 2144.34, "source": "snaptrade_api"})

    fixed_b2 = sanitize_cd_and_fdic_sweep_balance_history(bh_b2, txs_settled, cd_pos, raw_window_only=True)
    self.assertEqual(fixed_b2, 30)
    by_d_b2 = {p["date"]: p for p in bh_b2}
    self.assertAlmostEqual(float(by_d_b2["2026-12-30"]["balance"]), 1_218_066.18, places=2)
    self.assertAlmostEqual(float(by_d_b2["2026-12-29"]["balance"]), 1_216_000.0, places=2)
    self.assertAlmostEqual(float(by_d_b2["2026-12-01"]["balance"]), 1_020_000.0, places=2)

    # --- 3. Offline rollback of previously over-applied v1 negative shift (exact JING IRA + JING HSA topology) ---
    v_corrupt = empty_vault()
    v_corrupt["accounts"]["IRA_J"] = {
        "id": "IRA_J", "name": "JING IRA", "institution": "Fidelity",
        "type": "IRA", "taxBucket": "tax_deferred", "currentValue": 1_215_331.06, "asOf": "2027-01-02",
    }
    v_corrupt["accounts"]["HSA_J"] = {
        "id": "HSA_J", "name": "JING HSA", "institution": "Fidelity",
        "type": "HSA", "taxBucket": "hsa", "currentValue": 414_133.19, "asOf": "2027-01-02",
    }
    v_corrupt["positions"] = list(cd_pos) + [{
        "accountId": "HSA_J", "symbol": "69355NPP4",
        "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027",
        "assetClass": "Fixed Income", "isCoreCash": False,
        "quantity": 300_000.0, "lastPrice": 0.9995, "currentValue": 299_850.0, "costBasis": 299_850.0,
    }]
    v_corrupt["transactions"] = list(txs_settled) + [{
        "id": "hsa_cd", "date": "2026-12-30", "accountId": "HSA_J", "symbol": "69355NPP4",
        "description": "PNC BANK NATIONAL ASSOCIATION CD 4.80000% 12/31/2027",
        "action": "BUY: YOU BOUGHT PNC BANK CD", "category": "trade_buy", "amount": -300_000.0, "isSweep": False,
    }]
    # JING IRA: 2025-12-31 validly shifted (+2.20M); 2026-12-15..20 & 2026-12-24..25 corrupted by v1 shift=-1,099,937.20!
    v_corrupt["balanceHistory"] = [
        {"date": "2025-12-30", "accountId": "IRA_J", "balance": 317_426.96, "source": "snaptrade_api"},
        {"date": "2025-12-31", "accountId": "IRA_J", "balance": 326_511.67, "source": "snaptrade_api", "cdSweepShiftApplied": 2_202_110.32},
        {"date": "2026-01-01", "accountId": "IRA_J", "balance": 1_428_621.99, "source": "snaptrade_api", "cdSweepShiftApplied": -1_099_937.20},
        {"date": "2026-12-19", "accountId": "IRA_J", "balance": 2_123_113.47, "source": "snaptrade_api", "cdSweepShiftApplied": -1_099_937.20},
        {"date": "2026-12-20", "accountId": "IRA_J", "balance": 2_122_851.50, "source": "snaptrade_api", "cdSweepShiftApplied": -1_099_937.20},
        {"date": "2026-12-21", "accountId": "IRA_J", "balance": 1_027_572.40, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-22", "accountId": "IRA_J", "balance": 1_101_547.52, "cash": 0.01, "source": "snaptrade_api"},
        {"date": "2026-12-23", "accountId": "IRA_J", "balance": 1_118_048.78, "cash": 0.33, "source": "snaptrade_api"},
        {"date": "2026-12-24", "accountId": "IRA_J", "balance": 2_282_811.54, "source": "snaptrade_api", "cdSweepShiftApplied": -1_099_937.20},
        {"date": "2026-12-25", "accountId": "IRA_J", "balance": 2_282_811.54, "source": "snaptrade_api", "cdSweepShiftApplied": -1_099_937.20},
        {"date": "2026-12-26", "accountId": "IRA_J", "balance": 1_180_180.64, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-28", "accountId": "IRA_J", "balance": 1_231_038.24, "cash": 56.03, "source": "positions_csv"},
        {"date": "2026-12-30", "accountId": "IRA_J", "balance": 1_218_066.18, "cash": 2144.34, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2027-01-02", "accountId": "IRA_J", "balance": 1_215_331.06, "cash": 2229.16, "source": "snaptrade_api"},
        # JING HSA: validly shifted (+300,000.0) — MUST remain untouched!
        {"date": "2026-12-20", "accountId": "HSA_J", "balance": 339_454.91, "source": "snaptrade_api", "cdSweepShiftApplied": 300_000.0},
        {"date": "2026-12-21", "accountId": "HSA_J", "balance": 339_843.87, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2026-12-24", "accountId": "HSA_J", "balance": 401_409.49, "source": "snaptrade_api", "cdSweepShiftApplied": 300_000.0},
        {"date": "2026-12-26", "accountId": "HSA_J", "balance": 395_569.42, "source": "snaptrade_api", "eodSnapshot": True},
        {"date": "2027-01-02", "accountId": "HSA_J", "balance": 414_133.19, "cash": 860.47, "source": "snaptrade_api"},
    ]
    v_healed = copy.deepcopy(v_corrupt)
    rep1 = repair_snaptrade_vault_anomalies(v_healed)
    self.assertEqual(rep1["balancePointsFixed"], 5, rep1)
    by_k = {(p["accountId"], p["date"]): p for p in v_healed["balanceHistory"]}
    # Corrupted IRA_J points restored to exact true balances with cdSweepShiftVersion=2
    self.assertAlmostEqual(float(by_k[("IRA_J", "2026-01-01")]["balance"]), 328_684.79, places=2)
    self.assertAlmostEqual(float(by_k[("IRA_J", "2026-12-20")]["balance"]), 1_022_914.30, places=2)
    self.assertAlmostEqual(float(by_k[("IRA_J", "2026-12-24")]["balance"]), 1_182_874.34, places=2)
    self.assertAlmostEqual(float(by_k[("IRA_J", "2026-12-25")]["balance"]), 1_182_874.34, places=2)
    self.assertIsNone(by_k[("IRA_J", "2026-12-20")].get("cdSweepShiftApplied"))
    self.assertEqual(by_k[("IRA_J", "2026-12-20")].get("cdSweepShiftVersion"), 2)
    # Validly shifted 2025-12-31 IRA_J & all HSA_J points stayed untouched!
    self.assertAlmostEqual(float(by_k[("IRA_J", "2025-12-31")]["balance"]), 326_511.67, places=2)
    self.assertAlmostEqual(float(by_k[("HSA_J", "2026-12-20")]["balance"]), 339_454.91, places=2)
    self.assertAlmostEqual(float(by_k[("HSA_J", "2026-12-24")]["balance"]), 401_409.49, places=2)
    # Strictly idempotent on 2nd pass
    rep2 = repair_snaptrade_vault_anomalies(v_healed)
    self.assertEqual(rep2["balancePointsFixed"], 0, rep2)

    # --- 4. Bidirectional multi-device sync merge MUST NEVER re-infect healed curves ---
    for m_in_l, m_in_r in ((v_healed, v_corrupt), (v_corrupt, v_healed)):
      merged_m, summ_m = merge_vaults_for_sync(m_in_l, m_in_r, device_id="dev_cd_reg")
      m_by_k = {(p["accountId"], p["date"]): p for p in merged_m["balanceHistory"]}
      self.assertAlmostEqual(float(m_by_k[("IRA_J", "2026-01-01")]["balance"]), 328_684.79, places=2)
      self.assertAlmostEqual(float(m_by_k[("IRA_J", "2026-12-20")]["balance"]), 1_022_914.30, places=2)
      self.assertAlmostEqual(float(m_by_k[("IRA_J", "2026-12-24")]["balance"]), 1_182_874.34, places=2)
      self.assertAlmostEqual(float(m_by_k[("HSA_J", "2026-12-20")]["balance"]), 339_454.91, places=2)

    # --- 5. Structural overwrite guard blocks uniformly shifted incoming SnapTrade feed ---
    v_clean_base = empty_vault()
    v_clean_base["accounts"]["IRA_J"] = dict(v_corrupt["accounts"]["IRA_J"])
    for off in range(15):  # Dec 6..Dec 20 clean raw points
      di = (dt.date(2026, 12, 6) + dt.timedelta(days=off)).isoformat()
      v_clean_base["balanceHistory"].append({"date": di, "accountId": "IRA_J", "balance": 1_020_000.0 + off * 200.0, "source": "snaptrade_api"})
    v_clean_base["balanceHistory"].append({"date": "2026-12-21", "accountId": "IRA_J", "balance": 1_027_572.40, "source": "snaptrade_api", "eodSnapshot": True})
    v_clean_base["balanceHistory"].append({"date": "2027-01-02", "accountId": "IRA_J", "balance": 1_215_331.06, "cash": 2229.16, "source": "snaptrade_api"})

    bad_incoming_bh = [
        {"date": (dt.date(2026, 12, 6) + dt.timedelta(days=off)).isoformat(),
         "accountId": "IRA_J", "balance": 2_120_000.0 + off * 200.0, "source": "snaptrade_api"}
        for off in range(15)
    ] + [{"date": "2027-01-02", "accountId": "IRA_J", "balance": 1_215_331.06, "cash": 2229.16, "source": "snaptrade_api"}]
    merge_parsed_into_vault(v_clean_base, {
        "kind": "snaptrade_api",
        "accounts": {"IRA_J": dict(v_corrupt["accounts"]["IRA_J"])},
        "positions": [],
        "transactions": [],
        "balanceHistory": bad_incoming_bh,
    })
    post_m = {p["date"]: p["balance"] for p in v_clean_base["balanceHistory"] if p["accountId"] == "IRA_J"}
    self.assertAlmostEqual(float(post_m["2026-12-20"]), 1_022_800.0, places=2)

  def test_hyperliquid_24_7_weekend_holiday_quotes_and_scheduler(self) -> None:
    """Verify Hyperliquid 24/7 weekend & US-holiday quotes: session windows, exact 4 PM / 1 PM ET
    close baseline extraction & caching, direct HIP-3 xyz parity guard & collision blocklist,
    1x & leveraged/inverse ETF implied moves, partial overlay over stale CNBC POST_MKT quotes,
    enrichment cleanup on Monday CNBC open, and periodic weekend auto-sync scheduling."""
    import datetime as dt
    import time
    from zoneinfo import ZoneInfo
    from py.hyperliquid_quotes import (
        clear_hyperliquid_cache,
        fetch_hyperliquid_weekend_quotes,
        hyperliquid_ext_session_name,
        is_us_weekend_or_holiday_closed,
        last_us_regular_close_dt,
    )
    from py.market_quotes import enrich_positions_with_quotes
    from py.server import ExtQuoteAutoSyncManager, VaultStore

    et = ZoneInfo("America/New_York")
    clear_hyperliquid_cache()

    # --- 1. US weekend / holiday closure windows, session labels & exact last close timestamps ---
    ts_mon_reg = dt.datetime(2027, 1, 4, 11, 0, tzinfo=et).timestamp()
    ts_mon_ah = dt.datetime(2027, 1, 4, 17, 0, tzinfo=et).timestamp()
    ts_fri_ah = dt.datetime(2027, 1, 8, 19, 50, tzinfo=et).timestamp()
    ts_fri_closed = dt.datetime(2027, 1, 8, 20, 5, tzinfo=et).timestamp()
    ts_thu_nye_eve = dt.datetime(2026, 12, 31, 20, 30, tzinfo=et).timestamp()
    ts_fri_nyd_noon = dt.datetime(2027, 1, 1, 12, 0, tzinfo=et).timestamp()
    ts_fri_nyd_eve = dt.datetime(2027, 1, 1, 19, 0, tzinfo=et).timestamp()
    ts_sat_jan2 = dt.datetime(2027, 1, 2, 12, 55, tzinfo=et).timestamp()
    ts_sun_before = dt.datetime(2027, 1, 3, 19, 50, tzinfo=et).timestamp()
    ts_sun_open = dt.datetime(2027, 1, 3, 20, 0, tzinfo=et).timestamp()
    ts_mlk_noon = dt.datetime(2027, 1, 18, 12, 0, tzinfo=et).timestamp()
    ts_mlk_eve = dt.datetime(2027, 1, 18, 19, 0, tzinfo=et).timestamp()
    ts_xmas_noon = dt.datetime(2026, 12, 25, 12, 0, tzinfo=et).timestamp()

    self.assertFalse(is_us_weekend_or_holiday_closed(ts_mon_reg))
    self.assertFalse(is_us_weekend_or_holiday_closed(ts_mon_ah))
    self.assertFalse(is_us_weekend_or_holiday_closed(ts_fri_ah))
    self.assertTrue(is_us_weekend_or_holiday_closed(ts_fri_closed))
    self.assertEqual(hyperliquid_ext_session_name(ts_fri_closed), "weekend")
    self.assertEqual(last_us_regular_close_dt(ts_fri_closed).strftime("%Y-%m-%d %H:%M"), "2027-01-08 16:00")

    # Holiday eve (Thu Dec 31 20:30 ET) & Friday New Year's Day (all day because Sat follows!)
    self.assertTrue(is_us_weekend_or_holiday_closed(ts_thu_nye_eve))
    self.assertEqual(hyperliquid_ext_session_name(ts_thu_nye_eve), "holiday")
    self.assertTrue(is_us_weekend_or_holiday_closed(ts_fri_nyd_noon))
    self.assertTrue(is_us_weekend_or_holiday_closed(ts_fri_nyd_eve))
    self.assertEqual(hyperliquid_ext_session_name(ts_fri_nyd_noon), "holiday")
    self.assertEqual(last_us_regular_close_dt(ts_fri_nyd_noon).strftime("%Y-%m-%d %H:%M"), "2026-12-31 16:00")

    # Saturday Jan 2 -> weekend, last close is Thu Dec 31 16:00 ET (skips Fri Jan 1 holiday)
    self.assertTrue(is_us_weekend_or_holiday_closed(ts_sat_jan2))
    self.assertEqual(hyperliquid_ext_session_name(ts_sat_jan2), "weekend")
    self.assertEqual(last_us_regular_close_dt(ts_sat_jan2).strftime("%Y-%m-%d %H:%M"), "2026-12-31 16:00")
    self.assertTrue(is_us_weekend_or_holiday_closed(ts_sun_before))
    self.assertFalse(is_us_weekend_or_holiday_closed(ts_sun_open))

    # Monday holiday (MLK Day): closed during day, reopens 18:00 ET before Tuesday
    self.assertTrue(is_us_weekend_or_holiday_closed(ts_mlk_noon))
    self.assertEqual(hyperliquid_ext_session_name(ts_mlk_noon), "holiday")
    self.assertEqual(last_us_regular_close_dt(ts_mlk_noon).strftime("%Y-%m-%d %H:%M"), "2027-01-15 16:00")
    self.assertFalse(is_us_weekend_or_holiday_closed(ts_mlk_eve))

    # Christmas Day 2026 -> last regular close was Christmas Eve 13:00 ET half-day
    self.assertTrue(is_us_weekend_or_holiday_closed(ts_xmas_noon))
    self.assertEqual(last_us_regular_close_dt(ts_xmas_noon).strftime("%Y-%m-%d %H:%M"), "2026-12-24 13:00")

    # --- 2. Mocked Hyperliquid API: direct xyz, proxies, leveraged/inverse ETFs, collision guards & caching ---
    bar_15_open_ms = int(dt.datetime(2026, 12, 31, 15, 0, tzinfo=et).timestamp() * 1000)
    bar_15_close_ms = int(dt.datetime(2026, 12, 31, 15, 59, 59, 999000, tzinfo=et).timestamp() * 1000)
    candle_closes = {
        "ETH": 1600.0,
        "BTC": 50000.0,
        "xyz:TSLA": 400.0,
        "xyz:SP500": 7200.0,
        "xyz:XYZ100": 22000.0,
        "xyz:RAMP": 140.0,   # private company perp colliding with NYSE RAMP ($32) -> must reject!
        "xyz:FAKE": 95.0,    # unlisted ticker test
    }
    live_main = {"ETH": "1520.0", "BTC": "48000.0"}          # ETH -5.0%, BTC -4.0%
    live_xyz = {
        "xyz:TSLA": "396.0",      # -1.0%
        "xyz:SP500": "7128.0",    # -1.0%
        "xyz:XYZ100": "21780.0",  # -1.0%
        "xyz:CL": "89.33",        # Oil perp — must NOT match Colgate-Palmolive CL!
        "xyz:RAMP": "145.0",      # Private company perp — must NOT match NYSE RAMP!
        "xyz:FAKE": "97.0",       # Parity mismatch vs $20 stock -> must reject!
    }
    api_calls: list[str] = []

    def _fake_hl_post(body: dict[str, object]) -> object:
      typ = str(body.get("type") or "")
      if typ == "allMids":
        dex = str(body.get("dex") or "")
        api_calls.append(f"allMids:{dex}")
        return dict(live_xyz if dex == "xyz" else live_main)
      if typ == "candleSnapshot":
        req = body.get("req") or {}
        coin = str(req.get("coin") or "")
        api_calls.append(f"candle:{coin}")
        c_px = candle_closes.get(coin)
        if c_px is None:
          return []
        return [{"t": bar_15_open_ms, "T": bar_15_close_ms, "o": str(c_px), "c": str(c_px)}]
      return {}

    reg_closes = {
        "ETHD": 48.0,     # ETH x -2 -> -5% * -2 = +10% -> $52.80
        "TSLZ": 8.0,      # xyz:TSLA x -2 -> -1% * -2 = +2% -> $8.16
        "TSLA": 401.0,    # direct xyz:TSLA (400/401 = 0.9975 parity OK) -> -1% -> $396.99
        "BITU": 50.0,     # BTC x +2 -> -4% * +2 = -8% -> $46.00
        "VOO": 650.0,     # xyz:SP500 x +1 -> -1% -> $643.50
        "SQQQ": 20.0,     # xyz:XYZ100 x -3 -> -1% * -3 = +3% -> $20.60
        "EOG": 149.2,     # not on Hyperliquid -> omitted (preserves CNBC)
        "CL": 90.0,       # blocklisted oil symbol -> omitted!
        "RAMP": 32.0,     # blocklisted + parity fail -> omitted!
        "FAKE": 20.0,     # unlisted parity fail (95 vs 20) -> omitted!
    }

    # Weekday regular/after-hours must return empty dict (CNBC stays primary)
    self.assertEqual(
        fetch_hyperliquid_weekend_quotes(list(reg_closes.keys()), reg_closes, now_ts=ts_mon_ah, http_post=_fake_hl_post),
        {},
    )
    self.assertEqual(api_calls, [])

    # Saturday Jan 2 -> live Hyperliquid 24/7 quotes!
    hl_res = fetch_hyperliquid_weekend_quotes(list(reg_closes.keys()), reg_closes, now_ts=ts_sat_jan2, http_post=_fake_hl_post)
    self.assertEqual(sorted(hl_res.keys()), ["BITU", "ETHD", "SQQQ", "TSLA", "TSLZ", "VOO"])
    self.assertAlmostEqual(hl_res["ETHD"]["extPrice"], 52.80, places=2)
    self.assertAlmostEqual(hl_res["ETHD"]["extChangePct"], 10.0, places=2)
    self.assertEqual(hl_res["ETHD"]["extSession"], "weekend")
    self.assertEqual(hl_res["ETHD"]["extSource"], "hyperliquid")
    self.assertEqual(hl_res["ETHD"]["extProxy"], "ETH (-2x)")
    self.assertEqual(hl_res["ETHD"]["extNextTradeDate"], "2027-01-04")

    self.assertAlmostEqual(hl_res["TSLZ"]["extPrice"], 8.16, places=2)
    self.assertAlmostEqual(hl_res["TSLZ"]["extChangePct"], 2.0, places=2)
    self.assertEqual(hl_res["TSLZ"]["extProxy"], "xyz:TSLA (-2x)")

    self.assertAlmostEqual(hl_res["TSLA"]["extPrice"], 396.99, places=2)
    self.assertEqual(hl_res["TSLA"]["extProxy"], "xyz:TSLA")

    self.assertAlmostEqual(hl_res["BITU"]["extPrice"], 46.00, places=2)
    self.assertAlmostEqual(hl_res["BITU"]["extChangePct"], -8.0, places=2)
    self.assertEqual(hl_res["BITU"]["extProxy"], "BTC (+2x)")

    self.assertAlmostEqual(hl_res["VOO"]["extPrice"], 643.50, places=2)
    self.assertEqual(hl_res["VOO"]["extProxy"], "xyz:SP500")

    self.assertAlmostEqual(hl_res["SQQQ"]["extPrice"], 20.60, places=2)
    self.assertAlmostEqual(hl_res["SQQQ"]["extChangePct"], 3.0, places=2)
    self.assertEqual(hl_res["SQQQ"]["extProxy"], "xyz:XYZ100 (-3x)")

    # 2nd weekend poll with moved ETH price uses cached 4 PM ET candles (ZERO candleSnapshot calls!)
    candle_calls_first = [c for c in api_calls if c.startswith("candle:")]
    self.assertGreaterEqual(len(candle_calls_first), 5)
    api_calls.clear()
    live_main["ETH"] = "1440.0"  # ETH -10% -> ETHD +20% -> $57.60
    hl_res2 = fetch_hyperliquid_weekend_quotes(["ETHD", "TSLZ"], reg_closes, now_ts=ts_sat_jan2 + 300, http_post=_fake_hl_post)
    self.assertEqual([c for c in api_calls if c.startswith("candle:")], [])
    self.assertAlmostEqual(hl_res2["ETHD"]["extPrice"], 57.60, places=2)
    self.assertAlmostEqual(hl_res2["ETHD"]["extChangePct"], 20.0, places=2)

    # Holiday run (Fri Jan 1 New Year's Day) tags extSession='holiday'
    hl_hol = fetch_hyperliquid_weekend_quotes(["ETHD"], reg_closes, now_ts=ts_fri_nyd_noon, http_post=_fake_hl_post)
    self.assertEqual(hl_hol["ETHD"]["extSession"], "holiday")
    self.assertEqual(hl_hol["ETHD"]["extNextTradeDate"], "2027-01-04")

    # --- 3. Enrich positions with mixed Hyperliquid + CNBC quotes, then verify clean Monday handoff ---
    positions = [
        {"accountId": "A1", "symbol": "ETHD", "quantity": 1000.0, "lastPrice": 48.0, "currentValue": 48000.0, "costBasis": 48000.0, "dayGain": 0.0, "dayGainSource": "broker", "isCoreCash": False, "asOf": "2026-12-31"},
        {"accountId": "A1", "symbol": "EOG", "quantity": 100.0, "lastPrice": 149.2, "currentValue": 14920.0, "costBasis": 14920.0, "dayGain": 0.0, "dayGainSource": "broker", "isCoreCash": False, "asOf": "2026-12-31"},
    ]
    mixed_quotes = {
        "ETHD": dict({"symbol": "ETHD", "price": 48.0, "prevClose": 49.0, "tradeDate": "2026-12-31"}, **hl_res2["ETHD"]),
        "EOG": {
            "symbol": "EOG", "price": 149.2, "prevClose": 149.5, "tradeDate": "2026-12-31",
            "extPrice": 151.68, "extBasePrice": 149.2, "extSession": "post",
            "extTime": "2026-12-31T20:00:00-05:00", "extDate": "2026-12-31",
            "extNextTradeDate": "2027-01-04", "extSource": "cnbc",
        },
    }
    upd1 = enrich_positions_with_quotes(positions, fetcher=lambda _s: mixed_quotes, force=True)
    self.assertEqual(upd1, 2)
    self.assertEqual(positions[0]["extSession"], "weekend")
    self.assertEqual(positions[0]["extSource"], "hyperliquid")
    self.assertEqual(positions[0]["extProxy"], "ETH (-2x)")
    self.assertAlmostEqual(positions[0]["extGain"], 9600.0, places=2)
    self.assertEqual(positions[1]["extSession"], "post")
    self.assertEqual(positions[1]["extSource"], "cnbc")
    self.assertNotIn("extProxy", positions[1])

    # Monday pre-market CNBC quote replaces weekend Hyperliquid quote and cleanly strips extProxy
    mon_cnbc = {
        "ETHD": {
            "symbol": "ETHD", "price": 48.0, "prevClose": 49.0, "tradeDate": "2026-12-31",
            "extPrice": 55.0, "extBasePrice": 48.0, "extSession": "pre",
            "extTime": "2027-01-04T07:30:00-05:00", "extDate": "2027-01-04",
            "extNextTradeDate": "2027-01-04", "extSource": "cnbc",
        },
    }
    enrich_positions_with_quotes(positions, fetcher=lambda _s: mon_cnbc, force=True)
    self.assertEqual(positions[0]["extSession"], "pre")
    self.assertEqual(positions[0]["extSource"], "cnbc")
    self.assertNotIn("extProxy", positions[0])

    # --- 4. ExtQuoteAutoSyncManager actively ticks every interval on Saturday (24/7 mode!) ---
    with tempfile.TemporaryDirectory() as td:
      vpath = Path(td) / "vault.json"
      v0 = empty_vault()
      v0["accounts"] = {"A1": {"id": "A1", "name": "IRA", "institution": "Fidelity", "type": "Traditional IRA", "taxBucket": "tax_deferred", "currentValue": 48000.0, "cashValue": 0.0, "investedValue": 48000.0, "asOf": "2026-12-31"}}
      v0["positions"] = [{
          "accountId": "A1", "accountName": "IRA", "symbol": "ETHD", "description": "2x Short ETH",
          "quantity": 1000.0, "lastPrice": 48.0, "currentValue": 48000.0, "costBasis": 48000.0,
          "dayGain": 0.0, "dayGainPct": 0.0, "dayGainSource": "broker", "isCoreCash": False, "asOf": "2026-12-31",
      }]
      vpath.write_text(json.dumps(v0), encoding="utf-8")
      store = VaultStore(vpath)
      fake_now = [ts_sat_jan2]
      ticks = {"n": 0, "px": 52.80}

      def _wknd_fetcher(_syms: list[str]) -> dict[str, object]:
        ticks["n"] += 1
        return {
            "ETHD": {
                "symbol": "ETHD", "price": 48.0, "prevClose": 49.0, "tradeDate": "2026-12-31",
                "extPrice": ticks["px"], "extBasePrice": 48.0, "extSession": "weekend",
                "extTime": "2027-01-02T13:00:00-05:00", "extDate": "2027-01-02",
                "extNextTradeDate": "2027-01-04", "extSource": "hyperliquid", "extProxy": "ETH (-2x)",
                "extOnly": True,
            }
        }

      mgr = ExtQuoteAutoSyncManager(store, quote_fetcher=_wknd_fetcher, poll_interval_sec=0.02, clock_fn=lambda: fake_now[0])
      try:
        st0 = mgr.public_status()
        self.assertFalse(st0["inExtendedWindow"])
        self.assertTrue(st0["inWeekend247Window"])
        self.assertTrue(st0["autoSyncActiveNow"])
        mgr.start_auto_sync()
        fake_now[0] += 6.0
        deadline = time.time() + 3.0
        while ticks["n"] < 1 and time.time() < deadline:
          time.sleep(0.02)
        self.assertGreaterEqual(ticks["n"], 1)
        # Advance 5m on Saturday -> runs 2nd live tick automatically (NOT paused until Sunday!)
        prev_n = ticks["n"]
        ticks["px"] = 54.00
        fake_now[0] += 305.0
        deadline = time.time() + 3.0
        while ticks["n"] <= prev_n and time.time() < deadline:
          time.sleep(0.02)
        self.assertGreater(ticks["n"], prev_n)
        _, snap_sat = store.snapshot()
        self.assertAlmostEqual(snap_sat["positions"][0]["extPrice"], 54.00, places=2)
        self.assertEqual(snap_sat["positions"][0]["extProxy"], "ETH (-2x)")
      finally:
        mgr.stop_auto_sync()
        clear_hyperliquid_cache()


if __name__ == "__main__":
  unittest.main(verbosity=2)
