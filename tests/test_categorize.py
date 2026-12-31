"""Tests for categorize.py, on synthetic rows. Nothing here is real data; the sample tests are in test_samples.py."""

from datetime import date, timedelta
from pathlib import Path

import pytest

import actions
import categorize
import config
import db
import load
import queries

NO_RULES: list[dict] = []


def database(tmp_path: Path, *rows: tuple[str, str, float, str]):
    """A fresh database holding (account, date, amount, description) rows with ids r0, r1, ..."""
    connection = db.connect(tmp_path / "finance.db")
    with connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'test')",
            [(f"r{index}", account, day, amount, text, day[:7]) for index, (account, day, amount, text) in enumerate(rows)],
        )
    return connection


def results(connection) -> dict[str, tuple[str, str | None]]:
    """Each row's (category, transfer_id) by id."""
    return {row_id: (category, transfer_id)
            for row_id, category, transfer_id in connection.execute("SELECT id, category, transfer_id FROM transactions")}


def rules_from(tmp_path: Path, text: str) -> list[dict]:
    path = tmp_path / "rules.csv"
    path.write_text("pattern,category,match\n" + text, encoding="utf-8")
    return categorize.read_rules(path)


@pytest.mark.parametrize(("amex_day", "paired"), [("2026-10-10", True), ("2026-10-20", True), ("2026-10-05", True), ("2026-10-04", False)])
def test_legs_with_both_hints_pair_in_either_order_within_ten_days(tmp_path, amex_day, paired):
    connection = database(
        tmp_path,
        ("bofa_checking", "2026-10-15", -500.0, "AMERICAN EXPRESS DES:ACH PMT"),
        ("amex", amex_day, 500.0, "ONLINE PAYMENT - THANK YOU"),
    )
    categorize.categorize(connection, NO_RULES)
    assert (results(connection)["r0"] == ("transfer", "r1")) is paired


def test_equal_transfers_pair_one_to_one_by_closest_date(tmp_path):
    connection = database(
        tmp_path,
        ("bofa_checking", "2026-10-01", -200.0, "FID BKG SVC LLC DES:MONEYLINE"),
        ("bofa_checking", "2026-10-04", -200.0, "FID BKG SVC LLC DES:MONEYLINE"),
        ("fidelity_brokerage", "2026-10-02", 200.0, "Electronic Funds Transfer Received (Cash)"),
        ("fidelity_brokerage", "2026-10-05", 200.0, "Electronic Funds Transfer Received (Cash)"),
    )
    categorize.categorize(connection, NO_RULES)
    linked = results(connection)
    assert linked["r0"] == ("transfer", "r2") and linked["r1"] == ("transfer", "r3")


def test_hints_keep_a_purchase_and_a_refund_apart(tmp_path):
    connection = database(
        tmp_path,
        ("bofa_checking", "2026-10-04", -50.0, "TARGET 00012 CHICAGO IL"),
        ("amex", "2026-10-05", 50.0, "TARGET REFUND"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("uncategorized", None), "r1": ("uncategorized", None)}


@pytest.mark.parametrize("purchase", ["DEBIT CARD PURCHASE ACME RENT (Cash)", "DIRECT DEBIT ACME RENT (Cash)"])
@pytest.mark.parametrize("accounts", ["accounts.example.toml", "tests/accounts.toml"])  # hinted pairs first, and last
def test_a_purchase_from_fidelity_cash_never_pairs_with_an_equal_deposit(tmp_path, monkeypatch, accounts, purchase):
    settings = config.read_accounts(categorize.RULES_EXAMPLE.parent / accounts)
    monkeypatch.setattr(config, "ACCOUNTS", settings["accounts"])
    monkeypatch.setattr(config, "TRANSFER_PAIRS", settings["transfer_pairs"])
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-01", -500.0, purchase),
        ("bofa_checking", "2026-10-02", -500.0, "FID BKG SVC LLC DES:MONEYLINE"),
        ("fidelity_brokerage", "2026-10-03", 500.0, "Electronic Funds Transfer Received (Cash)"),
    )
    categorize.categorize(connection, rules_from(tmp_path, "RENT,housing,contains\n"))
    assert results(connection) == {"r0": ("housing", None), "r1": ("transfer", "r2"), "r2": ("transfer", "r1")}


@pytest.mark.parametrize("accounts", ["accounts.example.toml", "tests/accounts.toml"])
def test_money_passing_through_fidelity_cash_pairs_on_both_sides(tmp_path, monkeypatch, accounts):
    settings = config.read_accounts(categorize.RULES_EXAMPLE.parent / accounts)
    monkeypatch.setattr(config, "ACCOUNTS", settings["accounts"])
    monkeypatch.setattr(config, "TRANSFER_PAIRS", settings["transfer_pairs"])
    connection = database(
        tmp_path,
        ("bofa_checking", "2026-10-01", -500.0, "FID BKG SVC LLC DES:MONEYLINE"),
        ("fidelity_cash", "2026-10-02", 500.0, "Electronic Funds Transfer Received (Cash)"),
        ("fidelity_cash", "2026-10-03", -500.0, "TRANSFERRED TO VS X1-1 (Cash)"),
        ("fidelity_brokerage", "2026-10-03", 500.0, "TRANSFERRED FROM VS X1-2 (Cash)"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("transfer", "r1"), "r1": ("transfer", "r0"),
                                   "r2": ("transfer", "r3"), "r3": ("transfer", "r2")}


def test_a_card_paid_by_direct_debit_from_fidelity_cash_pairs_without_a_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "TRANSFER_PAIRS", [{"accounts": ("fidelity_cash", "amex"), "hints": {}}])
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-01", -80.0, "DIRECT DEBIT AMERICAN EXPRESS ACH PMT (Cash)"),
        ("amex", "2026-10-02", 80.0, "ONLINE PAYMENT - THANK YOU"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("transfer", "r1"), "r1": ("transfer", "r0")}


def test_a_lone_leg_falls_through_to_the_rules(tmp_path):
    connection = database(tmp_path, ("bofa_checking", "2026-10-19", -1104.0, "AMERICAN EXPRESS DES:ACH PMT"))
    categorize.categorize(connection, rules_from(tmp_path, "AMERICAN EXPRESS,shopping,contains\n"))
    assert results(connection) == {"r0": ("shopping", None)}


def test_investment_activity_is_never_spending(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_brokerage", "2026-10-30", -56.0, "REINVESTMENT FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash)"),
        ("fidelity_brokerage", "2026-10-30", 56.0, "DIVIDEND RECEIVED FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash)"),
        ("fidelity_roth", "2026-10-16", -625.0, "YOU BOUGHT FIDELITY 500 INDEX FUND (FXAIX) (Cash)"),
        ("fidelity_401k_old", "2026-11-03", 392.0, "Change In Market Value FID FREEDOM 2065 K"),
        ("fidelity_401k_old", "2026-10-26", 3.0, "REVENUE CREDIT FID FREEDOM 2065 K"),
    )
    categorize.categorize(connection, NO_RULES)
    assert {category for category, _ in results(connection).values()} == {"investment"}


def test_employer_money_counts_for_the_hsa_but_not_the_401k(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_401k", "2026-10-15", 900.0, "Contributions AF TRGT DATE 2065 R6"),
        ("fidelity_401k", "2026-10-15", 300.0, "Contributions EMPLOYER MATCH AF TRGT DATE 2065 R6"),
        ("fidelity_hsa", "2026-10-15", 50.0, "CONTRIBUTION EMPLOYER (Cash)"),
        ("fidelity_brokerage", "2026-10-15", 75.0, "CONTRIBUTION (Cash)"),  # no cap: not a contribution
    )
    categorize.categorize(connection, NO_RULES)
    assert [category for category, _ in results(connection).values()] == [
        "retirement", "employer_match", "retirement", config.UNSORTED
    ]


@pytest.mark.parametrize("source", ["fidelity_cash", "fidelity_brokerage"])
def test_a_roth_contribution_from_cash_or_a_brokerage_stays_retirement(tmp_path, source):
    connection = database(
        tmp_path,
        (source, "2026-10-15", -625.0, "TRANSFERRED TO VS X1-1 (Cash)"),
        ("fidelity_roth", "2026-10-15", 625.0, "CONTRIBUTION CURRENT YEAR (Cash)"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("transfer", "r1"), "r1": ("retirement", "r0")}


def test_a_rollover_between_401k_plans_is_a_transfer(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_401k_old", "2026-11-03", -5326.0, "Withdrawals FID FREEDOM 2065 K"),
        ("fidelity_401k", "2026-11-04", 5326.0, "Contributions AF TRGT DATE 2065 R6"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("transfer", "r1"), "r1": ("transfer", "r0")}


def test_coffee_on_the_hsa_card_is_not_a_fee(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_hsa", "2026-10-15", -5.0, "DEBIT CARD PURCHASE COFFEE SHOP (Cash)"),
        ("fidelity_cash", "2026-10-16", -20.0, "DEBIT CARD PURCHASE FEEDING AMERICA (Cash)"),
        ("fidelity_hsa", "2026-10-17", -2.0, "FEES CHARGED (Cash)"),
    )
    categorize.categorize(connection, rules_from(tmp_path, "COFFEE,dining,contains\n"))
    assert [category for category, _ in results(connection).values()] == ["dining", "uncategorized", "investment"]


def test_a_debit_card_purchase_goes_to_the_rules_whatever_its_merchant_is_called(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-15", -30.0, "DEBIT CARD PURCHASE CITY PARKING FEE (Cash)"),
        ("fidelity_hsa", "2026-10-16", -40.0, "DEBIT CARD PURCHASE MATCH PHARMACY (Cash)"),
        ("fidelity_cash", "2026-10-17", -5.0, "DEBIT CARD FEE (Cash)"),  # Fidelity's own
    )
    categorize.categorize(connection, rules_from(tmp_path, "PARKING,transit,contains\nPHARMACY,health,contains\n"))
    assert [category for category, _ in results(connection).values()] == ["transit", "health", "investment"]


def test_a_bill_by_direct_debit_goes_to_the_rules_except_on_an_account_with_a_cap(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-15", -300.0, "DIRECT DEBIT ACME HOA FEES (Cash)"),
        ("fidelity_401k", "2026-10-16", 400.0, "DIRECT DEBIT CONTRIBUTION"),
    )
    categorize.categorize(connection, rules_from(tmp_path, "HOA,housing,contains\n"))
    assert [category for category, _ in results(connection).values()] == ["housing", "retirement"]


def test_money_market_rows_in_a_fidelity_cash_account_are_investment(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-30", 1.0, "DIVIDEND RECEIVED FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash)"),
        ("fidelity_cash", "2026-10-30", -1.0, "REINVESTMENT FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash)"),
        ("bofa_checking", "2026-10-30", 1.0, "INTEREST EARNED"),  # BofA rows never take pass 1
    )
    categorize.categorize(connection, NO_RULES)
    assert [category for category, _ in results(connection).values()] == ["investment", "investment", config.UNSORTED]


def test_rules_apply_top_to_bottom_and_regex_works(tmp_path):
    rules = rules_from(tmp_path, "TRADER JOE,groceries,contains\nJOE,dining,contains\n^CTA,transit,regex\n")
    connection = database(
        tmp_path,
        ("amex", "2026-10-01", -40.0, "TRADER JOE S #0007 CHICAGO IL"),
        ("amex", "2026-10-02", -18.0, "JOE'S DINER"),
        ("bofa_checking", "2026-10-03", -2.5, "cta  ventra"),
        ("bofa_checking", "2026-10-04", -2.5, "PURCHASE CTA VENTRA"),
    )
    categorize.categorize(connection, rules)
    assert [category for category, _ in results(connection).values()] == ["groceries", "dining", "transit", "uncategorized"]


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("COSTCO,snacks,contains\n", "line 2: 'snacks' isn't a category"),
        ("(unclosed,dining,regex\n", "line 2: the regex doesn't compile"),
        ("COSTCO,groceries,startswith\n", "line 2: match must be contains or regex"),
        (",groceries,contains\n", "line 2: the pattern is empty"),
    ],
)
def test_bad_rules_are_rejected_with_their_line(tmp_path, line, message):
    with pytest.raises(categorize.RulesError, match=message):
        rules_from(tmp_path, line)


def test_problems_name_the_line_of_the_file_after_a_blank_one(tmp_path):
    with pytest.raises(categorize.RulesError, match="line 5: 'snacks' isn't a category"):
        rules_from(tmp_path, "METRA,transit,contains\n\n\nCOSTCO,snacks,contains\n")
    config.SPLITS_PATH.write_text("id,line,category,amount,memo\n\n\nr0,1,snacks,-5.00,\n", encoding="utf-8")
    assert categorize.read_splits()["r0"][0]["file_line"] == 4


@pytest.mark.parametrize("cell", ["nan", "inf", "1e999"])
@pytest.mark.parametrize("name", ["min", "max"])
def test_a_min_or_max_that_is_no_finite_amount_is_refused(name, cell):
    config.RULES_PATH.write_text(f"pattern,category,match,{name}\nCOSTCO,gas,contains,{cell}\n", encoding="utf-8")
    with pytest.raises(categorize.RulesError, match=f"line 2: {name} must be an amount in dollars, not '{cell}'"):
        categorize.read_rules(config.RULES_PATH)


@pytest.mark.parametrize("header", ["Account", " max"])
def test_a_condition_column_written_another_way_is_refused_not_ignored(header):
    config.RULES_PATH.write_text(f"pattern,category,match,{header}\nCOSTCO,gas,contains,1\n", encoding="utf-8")
    with pytest.raises(categorize.RulesError, match=f"the first line has '{header}'; write it {header.strip().lower()},"):
        categorize.read_rules(config.RULES_PATH)


def test_a_quote_never_closed_in_splits_is_named_and_stops_a_save(tmp_path):
    connection = database(tmp_path, ("amex", "2026-10-04", -3.0, "CAFE"), ("amex", "2026-10-05", -5.0, "TRAIN"))
    text = 'id,line,category,amount,memo\nr0,1,dining,-3.00,"beans\nr1,1,travel,-5.00,\n'
    config.SPLITS_PATH.write_text(text, encoding="utf-8")
    [problem] = categorize.split_problems(connection)
    assert problem["reason"] == ("splits.csv, row 2: a quote opened there is never closed, "
                                 "so the rows after it can't be read")
    with pytest.raises(categorize.SplitsError, match="never closed"):
        actions.save_split("r1", [{"category": "travel", "amount": -5.0, "memo": ""}])
    assert config.SPLITS_PATH.read_text(encoding="utf-8") == text


def test_rules_and_splits_in_windows_encoding_are_refused_by_name():
    config.RULES_PATH.write_bytes("pattern,category,match\nCAFÉ,dining,contains\n".encode("cp1252"))
    with pytest.raises(categorize.RulesError, match="rules.csv isn't saved as UTF-8"):
        categorize.read_rules(config.RULES_PATH)
    config.SPLITS_PATH.write_bytes("id,line,category,amount,memo\nr0,1,dining,-5.00,CAFÉ\n".encode("cp1252"))
    with pytest.raises(categorize.SplitsError, match="splits.csv isn't saved as UTF-8"):
        categorize.read_splits()


def test_an_import_goes_on_when_rules_or_splits_are_in_windows_encoding():
    config.SPLITS_PATH.write_bytes("id,line,category,amount,memo\nr0,1,dining,-5.00,CAFÉ\n".encode("cp1252"))
    actions.rerun_rules()
    assert actions.split_lines_spent("r0") == []
    config.RULES_PATH.write_bytes("pattern,category,match\nCAFÉ,dining,contains\n".encode("cp1252"))
    [result] = actions.recategorize_after([])
    assert result["file"] == "rules.csv" and "UTF-8" in result["error"]


def test_a_rule_is_not_added_to_a_file_in_windows_encoding():
    row = {"merchant": "METRA", "pattern": "METRA", "category": "transit", "descriptions": ["METRA MOBILE"]}
    for path, add in ((config.RULES_PATH, actions.add_rules), (config.ITEM_RULES_PATH, actions.add_item_rules)):
        broken = "pattern,category,match\nCAFÉ,dining,contains\n".encode("cp1252")
        path.write_bytes(broken)
        assert f"{path.name} isn't saved as UTF-8" in add([row])["METRA"]
        assert path.read_bytes() == broken
        path.unlink()


def test_a_rule_added_to_a_file_with_windows_line_ends_keeps_one_kind(tmp_path):
    config.RULES_PATH.write_bytes(b"\xef\xbb\xbfpattern,category,match\r\nCAFE,dining,contains\r\n")
    actions.add_rule("METRA", "transit")
    assert config.RULES_PATH.read_text(encoding="utf-8") == (
        "pattern,category,match\nCAFE,dining,contains\nMETRA,transit,contains\n")
    assert b"\r\r" not in config.RULES_PATH.read_bytes()


def test_a_new_rule_recategorizes_everything(tmp_path):
    connection = database(tmp_path, ("amex", "2026-09-01", -12.0, "METRA MOBILE"), ("amex", "2026-10-01", -12.0, "METRA MOBILE"))
    categorize.categorize(connection, NO_RULES)
    assert {category for category, _ in results(connection).values()} == {"uncategorized"}
    categorize.categorize(connection, rules_from(tmp_path, "METRA,transit,contains\n"))
    assert {category for category, _ in results(connection).values()} == {"transit"}


@pytest.mark.parametrize(
    ("description", "key"),
    [
        ("COSTCO WHSE #0123 CHICAGO IL", "COSTCO WHSE CHICAGO IL"),
        ("7-ELEVEN 00036 00037CHICAGO IL", "ELEVEN CHICAGO IL"),
        ("VENMO DES:PAYMENT ID:0000000000011 INDN:REDACTED CO ID:0000000012 WEB",
         "VENMO DES:PAYMENT ID INDN:REDACTED CO ID WEB"),
    ],
)
def test_merchant_keys_drop_store_numbers(description, key):
    assert categorize.merchant_key(description) == key


def test_the_report_groups_uncategorized_rows_largest_first(tmp_path):
    connection = database(
        tmp_path,
        ("amex", "2026-10-01", -4.0, "7-ELEVEN 00036 CHICAGO IL"),
        ("amex", "2026-10-08", -5.0, "7-ELEVEN 00041 CHICAGO IL"),
        ("amex", "2026-10-09", -82.0, "ANTHROPIC SAN FRANCISCO CA"),
        ("amex", "2026-09-09", -82.0, "ANTHROPIC SAN FRANCISCO CA"),
    )
    categorize.categorize(connection, NO_RULES)
    report = categorize.uncategorized_report(connection, "2026-10")
    assert [(group["merchant"], group["count"], group["total"], group["pattern"]) for group in report] == [
        ("ANTHROPIC SAN FRANCISCO CA", 1, -82.0, "ANTHROPIC SAN FRANCISCO CA"),
        ("ELEVEN CHICAGO IL", 2, -9.0, "7-ELEVEN"),
    ]


@pytest.mark.parametrize(
    ("descriptions", "pattern"),
    [
        (["COSTCO WHSE #0123 CHICAGO IL"], "COSTCO WHSE"),
        (["7-ELEVEN 00036 CHICAGO IL", "7-ELEVEN 00041 CHICAGO IL"], "7-ELEVEN"),
        (["TST* POTBELLY - 0123 CHICAGO IL"], "TST* POTBELLY"),
        (["SQ *BLUE CAFE  Chicago", "SQ *BLUE CAFE EVANSTON"], "SQ *BLUE CAFE"),
        (["00036 METRA MOBILE", "00041 METRA MOBILE"], "MOBILE"),  # no leading word in common
        # Never a payment app's prefix alone: it would take every purchase paid that way.
        (["APLPAY 7-ELEVEN 00036 CHICAGO IL"], "APLPAY 7-ELEVEN"),
        (["TST* 1234 CAFE"], "TST* 1234 CAFE"),
        (["SQ *76 10012345 CHICAGO IL"], "SQ *76"),
        (["PAYPAL *4U STORE 0123"], "PAYPAL *4U STORE"),
        (["TST* 1234 CAFE", "TST* 1235 CAFE"], "CAFE"),
        (["TST* 1234 BLUE CAFE CHICAGO IL", "TST* 1235 BLUE CAFE CHICAGO IL"], "BLUE CAFE CHICAGO IL"),
        (["0036 PAYPAL ZED", "0041 PAYPAL ZED"], "ZED"),
        # Nor Fidelity's words for every debit card purchase.
        (["DEBIT CARD PURCHASE 7-ELEVEN 00036 CHICAGO IL"], "7-ELEVEN"),
        (["DEBIT CARD PURCHASE BLUE CAFE 12", "DEBIT CARD PURCHASE BLUE CAFE 13"], "BLUE CAFE"),
        (["DEBIT CARD PURCHASE"], "DEBIT CARD PURCHASE"),
        (["CHECKCARD 1004 TRADER JOE S #0123 CHICAGO IL"], "TRADER JOE S"),
        (["CHECKCARD 1004 BLUE CAFE 12", "CHECKCARD 1009 BLUE CAFE 13"], "BLUE CAFE"),
    ],
)
def test_the_suggested_pattern_matches_every_row_it_came_from(descriptions, pattern):
    suggestion = categorize.suggested_pattern(descriptions)
    assert suggestion == pattern
    assert all(suggestion in load.normalize(description) for description in descriptions)


def test_a_rule_on_the_banks_card_word_is_not_offered_for_another_merchant():
    group = {"merchant": categorize.merchant_key("CHECKCARD 1009 BLUE CAFE IL")}
    rules = [{"pattern": "CHECKCARD", "category": "groceries", "match": "contains"}]
    assert categorize.suggest_category(group, rules, {}, {"groceries"}) == ("", "")


def test_the_suggested_pattern_is_text_from_a_description_when_digits_sit_inside_the_words():
    assert categorize.suggested_pattern(["A12B34C", "A56B78C"]) == "A12B34C"
    # "IL" is in both, but a rule on so short a word would take other merchants' rows too.
    assert categorize.suggested_pattern(["SHOP12NOW IL", "SHOP34NOW IL"]) == "SHOP12NOW IL"


def test_the_rules_file_starts_from_the_example(tmp_path):
    path = categorize.ensure_rules_file(tmp_path / "data" / "rules.csv")
    assert path.read_text(encoding="utf-8") == categorize.RULES_EXAMPLE.read_text(encoding="utf-8")
    assert [rule["category"] for rule in categorize.read_rules(path)][:2] == ["groceries", "groceries"]


@pytest.mark.parametrize(("description", "category"), [
    ("RENT PAYMENT", "housing"),
    ("ACME RENT", "housing"),
    ("Acme Rent #12", "housing"),
    ("CHARITABLE CONTRIBUTION", "uncategorized"),  # a gift, not retirement saving
    ("PARENT TEACHER SHOP", "uncategorized"),
    ("CAR RENTAL", "uncategorized"),
])
def test_the_examples_rent_rule_matches_the_word_only(description, category):
    assert categorize.rule_category(description, categorize.read_rules(categorize.RULES_EXAMPLE)) == category


def test_a_contribution_to_a_capped_account_needs_no_example_rule(tmp_path):
    connection = database(tmp_path, ("fidelity_roth", "2026-10-15", 625.0, "CONTRIBUTION CURRENT YEAR (Cash)"),
                          ("bofa_checking", "2026-10-16", -50.0, "FOOD PANTRY CONTRIBUTION"))
    categorize.categorize(connection, categorize.read_rules(categorize.RULES_EXAMPLE))
    assert [category for category, _ in results(connection).values()] == ["retirement", "uncategorized"]


def test_going_out_is_a_spending_category_rules_can_use(tmp_path):
    rules = rules_from(tmp_path, "KINGS HEAD PUB,Going Out,contains\n")
    assert rules[0]["category"] == "going out"
    assert categorize.rule_category("KINGS HEAD PUB CHICAGO IL", rules) == "going out"
    assert "going out" in categorize.config.SPENDING_CATEGORIES


# ---------------------------------------------------------------- moves between your own accounts

# December with 1,500 of real spending on the card, and the card paid from the bank.
CARD = (("amex", "2026-12-03", -1500.0, "COSTCO WHSE"), ("bofa_checking", "2026-12-20", -1500.0, "AMERICAN EXPRESS DES:ACH PMT"),
        ("amex", "2026-12-21", 1500.0, "ONLINE PAYMENT - THANK YOU"))
WIRE_IN = ("bofa_checking", "2026-12-15", 4000.0, "WIRE TYPE:WIRE IN DATE:261215 ORIG:SOMEONE")
WIRE_OUT = ("fidelity_cash", "2026-12-14", -4000.0, "WIRE TRANSFER TO BANK (Cash)")
EFT_IN = ("bofa_checking", "2026-12-15", 4000.0, "FID BKG SVC LLC DES:MONEYLINE")
BARE = ("fidelity_cash", "2026-12-14", -4000.0, "WITHDRAWAL (Cash)")
OWN = "WIRE TYPE:WIRE IN,transfer,contains\n"
UNSORTED = config.UNSORTED


def sorted_rows(tmp_path: Path, rows: tuple, rules: str = "") -> tuple[dict[str, tuple[str, str | None]], float]:
    """Each row's (category, transfer_id) by id, r0 being the first, and December's spending."""
    connection = database(tmp_path, *rows)
    categorize.categorize(connection, rules_from(tmp_path, rules))
    return results(connection), queries.income_and_spending(tmp_path / "finance.db").loc["2026-12", "spending"]


@pytest.mark.parametrize(("rows", "rules", "spending"), [
    ((WIRE_IN,), "", 1500.0),
    ((WIRE_IN, WIRE_OUT), "", 1500.0),
    ((EFT_IN,), "", 1500.0),
    ((WIRE_IN, BARE), OWN, 1500.0),
    ((WIRE_IN, BARE), "", 5500.0),  # only a rule may take a plainly worded partner
    ((WIRE_OUT,), "", 5500.0),  # unknown money out could be a real bill
    ((WIRE_IN, (*WIRE_OUT[:2], -3985.0, WIRE_OUT[3])), "", 5485.0),  # a fee taken off: not the same amount
])
def test_december_when_the_card_was_paid_with_money_from_another_account(tmp_path, rows, rules, spending):
    assert sorted_rows(tmp_path, CARD + rows, rules)[1] == spending


def test_a_wire_with_both_sides_is_linked_and_one_alone_is_unsorted(tmp_path):
    both, _ = sorted_rows(tmp_path, (WIRE_IN, WIRE_OUT))
    assert both == {"r0": ("transfer", "r1"), "r1": ("transfer", "r0")}
    (tmp_path / "alone").mkdir()
    alone, _ = sorted_rows(tmp_path / "alone", (WIRE_IN, CARD[0]))
    assert alone["r0"] == (UNSORTED, None)


@pytest.mark.parametrize("account", ["fidelity_cash", "fidelity_brokerage"])
@pytest.mark.parametrize("words", ["WIRE TRANSFER TO BANK", "WIRE TRANSFER TO BANK (Cash)"])  # without and with the ending of the file
def test_fidelitys_own_words_for_a_wire_need_no_rule(tmp_path, account, words):
    found, spending = sorted_rows(tmp_path, (*CARD, WIRE_IN, (account, "2026-12-14", -4000.0, words)))
    assert found["r3"] == ("transfer", "r4") and found["r4"] == ("transfer", "r3") and spending == 1500


@pytest.mark.parametrize(("day", "rules", "linked"), [
    ("2026-12-10", "", True), ("2026-12-09", "", False),  # 5 days, then 6
    ("2026-12-09", OWN, True), ("2026-12-05", OWN, True), ("2026-12-04", OWN, False),  # yours by a rule: 10, then 11
])
def test_how_far_apart_two_wires_may_be(tmp_path, day, rules, linked):
    found, _ = sorted_rows(tmp_path, (WIRE_IN, (WIRE_OUT[0], day, *WIRE_OUT[2:])), rules)
    assert (found["r0"][1] == "r1") is linked


def test_a_transfer_with_its_hint_pairs_up_to_ten_days_apart(tmp_path):
    late = ("fidelity_brokerage", "2026-12-25", 500.0, "Electronic Funds Transfer Received (Cash)")
    found, spending = sorted_rows(tmp_path, (("bofa_checking", "2026-12-15", -500.0, "FID BKG SVC LLC DES:MONEYLINE"), late))
    assert found["r0"] == ("transfer", "r1") and spending == 0


@pytest.mark.parametrize("other", [
    ("bofa_checking", "2026-12-14", -4000.0, "ZELLE TRANSFER TO BOB"),
    ("bofa_checking", "2026-12-14", -4000.0, "WIRE TRANSFER FEE REVERSAL"),
    ("bofa_checking", "2026-12-14", -4000.0, "RETURNED WIRE TRANSFER"),
    ("bofa_checking", "2026-12-14", -4000.0, "DEBIT CARD PURCHASE MONEY TRANSFER SHOP (Cash)"),
    ("bofa_checking", "2026-12-14", -4000.0, "DIRECT DEBIT ACME TRANSFER (Cash)"),
    ("bofa_checking", "2026-12-14", -4000.0, "CHECK PAID 101"),
])
@pytest.mark.parametrize("rules", ["", "WIRE RECEIVED,transfer,contains\n"])
def test_what_is_never_the_other_side_of_a_move(tmp_path, other, rules):
    arrived = ("fidelity_household", "2026-12-15", 4000.0, "WIRE RECEIVED (Cash)")
    found, _ = sorted_rows(tmp_path, (arrived, other), rules)
    assert found["r0"][1] is None and found["r1"][1] is None and found["r1"][0] != "transfer"


def test_a_row_a_rule_gives_a_real_category_is_left_alone(tmp_path):
    rent = ("fidelity_cash", "2026-12-14", -4000.0, "WIRE TRANSFER TO LANDLORD")
    found, spending = sorted_rows(tmp_path, (WIRE_IN, rent), "LANDLORD,housing,contains\n")
    assert found == {"r0": (UNSORTED, None), "r1": ("housing", None)} and spending == 4000


def test_a_rent_wire_alone_is_spending_and_a_gift_wire_is_unsorted(tmp_path):
    rows = (("bofa_checking", "2026-12-02", -2000.0, "WIRE TYPE:WIRE OUT BNF:LANDLORD"),
            ("bofa_checking", "2026-12-24", 250.0, "WIRE TYPE:WIRE IN ORIG:AUNT"))
    found, spending = sorted_rows(tmp_path, rows)
    assert found == {"r0": ("uncategorized", None), "r1": (UNSORTED, None)} and spending == 2000


def test_an_equal_paycheck_is_never_the_other_side(tmp_path):
    pay = ("bofa_checking", "2026-12-15", 4000.0, "ACME CORP DES:PAYROLL")
    found, spending = sorted_rows(tmp_path, (pay, WIRE_OUT))
    assert found == {"r0": (UNSORTED, None), "r1": ("uncategorized", None)} and spending == 4000
    (tmp_path / "ruled").mkdir()
    found, _ = sorted_rows(tmp_path / "ruled", (pay, WIRE_OUT), "PAYROLL,income,contains\n")
    assert found["r0"] == ("income", None)


def test_a_returned_wire_does_not_lower_spending(tmp_path):
    rows = (("bofa_checking", "2026-12-02", -4000.0, "WIRE TYPE:WIRE OUT"), ("bofa_checking", "2026-12-04", 4000.0, "RETURNED WIRE"))
    found, _ = sorted_rows(tmp_path, rows)
    assert found == {"r0": ("uncategorized", None), "r1": (UNSORTED, None)}


@pytest.mark.parametrize("rules", ["", OWN])
def test_two_possible_partners_mean_no_match(tmp_path, rules):
    second = ("fidelity_brokerage", "2026-12-15", -4000.0, "WIRE TRANSFER TO BANK (Cash)")
    found, spending = sorted_rows(tmp_path, (WIRE_IN, WIRE_OUT, second), rules)
    assert [partner for _, partner in found.values()] == [None] * 3 and spending == 8000


def test_two_plain_partners_mean_no_match_for_a_rule(tmp_path):
    found, _ = sorted_rows(tmp_path, (WIRE_IN, BARE, ("fidelity_cash", "2026-12-16", *BARE[2:])), OWN)
    assert [partner for _, partner in found.values()] == [None] * 3


def test_equal_wires_both_ways_of_one_pair_link_in_date_order(tmp_path):
    rows = (WIRE_OUT, ("fidelity_cash", "2026-12-16", *WIRE_OUT[2:]), WIRE_IN, ("bofa_checking", "2026-12-17", *WIRE_IN[2:]))
    found, _ = sorted_rows(tmp_path, rows)
    assert found == {"r0": ("transfer", "r2"), "r1": ("transfer", "r3"), "r2": ("transfer", "r0"), "r3": ("transfer", "r1")}


def test_a_contribution_wired_from_the_bank_stays_one_and_a_rollover_becomes_a_transfer(tmp_path):
    rows = (("bofa_checking", "2026-12-01", -600.0, "WIRE TYPE:WIRE OUT"),
            ("fidelity_roth", "2026-12-02", 600.0, "EFT CONTRIBUTION CURRENT YEAR (Cash)"),
            ("fidelity_401k_old", "2026-12-10", -900.0, "ROLLOVER OUT"),
            ("fidelity_roth", "2026-12-11", 900.0, "ROLLOVER CONTRIBUTION"))
    found, _ = sorted_rows(tmp_path, rows)
    assert found == {"r0": ("transfer", "r1"), "r1": ("retirement", "r0"), "r2": ("transfer", "r3"), "r3": ("transfer", "r2")}


AMEX_PAYMENT = "AMERICAN EXPRESS DES:ACH PMT"


@pytest.mark.parametrize(("paid", "card_rows", "category"), [
    ("2026-12-10", ("2026-12-20",), "transfer"),  # 10 days on: the card's side can still come
    ("2026-12-10", ("2026-12-21",), "uncategorized"),  # it would be here: a second Amex, not connected
    ("2026-12-02", ("2026-12-15", "2026-12-28"), "uncategorized"),  # from before the card's rows start
    ("2026-12-10", (), "transfer"),  # the card has no rows at all
])
def test_a_card_payment_alone_waits_only_until_the_cards_side_would_be_here(tmp_path, paid, card_rows, category):
    rows = (("bofa_checking", paid, -800.0, AMEX_PAYMENT), *(("amex", day, -50.0, "COSTCO") for day in card_rows))
    found, spending = sorted_rows(tmp_path, rows)
    assert found["r0"] == (category, None)
    assert spending == 50 * len(card_rows) + (800 if category == "uncategorized" else 0)


@pytest.mark.parametrize(("newest", "category"), [("2027-01-24", "transfer"), ("2027-01-25", "uncategorized")])
def test_a_payment_to_a_card_never_imported_waits_45_days_by_its_own_accounts_rows(tmp_path, newest, category):
    rows = (("bofa_checking", "2026-12-10", -800.0, AMEX_PAYMENT), ("bofa_checking", newest, -5.0, "CORNER CAFE"))
    found, spending = sorted_rows(tmp_path, rows)
    assert found["r0"] == (category, None) and spending == (0 if category == "transfer" else 800)


def test_a_deposit_alone_with_its_hint_becomes_unsorted_when_its_wait_is_over(tmp_path):
    found, _ = sorted_rows(tmp_path, (EFT_IN, ("fidelity_cash", "2026-12-30", -5.0, "CORNER CAFE")))
    assert found["r0"] == (UNSORTED, None)


def test_a_card_payment_never_takes_a_wire_to_another_account(tmp_path):
    rows = (("bofa_checking", "2026-12-10", -800.0, AMEX_PAYMENT), ("fidelity_cash", "2026-12-11", 800.0, "WIRE RECEIVED (Cash)"))
    found, _ = sorted_rows(tmp_path, rows)
    assert found == {"r0": ("transfer", None), "r1": (UNSORTED, None)}


def test_a_debit_card_purchase_with_the_hints_words_is_spending(tmp_path):
    rows = (("bofa_checking", "2026-12-10", -600.0, "CHECKCARD 1210 AMERICAN EXPRESS TRAVEL"),
            ("bofa_checking", "2026-12-20", 80.0, "CHECKCARD 1220 AMERICAN EXPRESS TRAVEL"))
    found, spending = sorted_rows(tmp_path, rows)
    assert {category for category, _ in found.values()} == {"uncategorized"} and spending == 520


def test_only_a_payment_on_a_card_is_unsorted_and_a_refund_lowers_spending(tmp_path):
    rows = (CARD[0], ("amex", "2026-12-10", 200.0, "COSTCO WHSE"), ("amex", "2026-12-21", 700.0, "ONLINE PAYMENT - THANK YOU"))
    found, spending = sorted_rows(tmp_path, rows)
    assert found["r1"] == ("uncategorized", None) and found["r2"] == (UNSORTED, None) and spending == 1300


def test_money_from_a_friend_is_unsorted_until_a_rule_says_what_it_was(tmp_path):
    zelle = ("bofa_checking", "2026-12-18", 100.0, "ZELLE PAYMENT FROM BOB")
    assert sorted_rows(tmp_path, (*CARD, zelle))[1] == 1500
    (tmp_path / "ruled").mkdir()
    assert sorted_rows(tmp_path / "ruled", (*CARD, zelle), "ZELLE PAYMENT FROM BOB,dining,contains\n")[1] == 1400


def test_a_move_across_a_month_end_is_in_neither_months_spending(tmp_path):
    rows = (("fidelity_cash", "2026-11-30", *WIRE_OUT[2:]), ("bofa_checking", "2026-12-02", *WIRE_IN[2:]), *CARD)
    connection = database(tmp_path, *rows)
    categorize.categorize(connection, NO_RULES)
    assert queries.income_and_spending(tmp_path / "finance.db")["spending"].to_dict() == {"2026-11": 0.0, "2026-12": 1500.0}


def test_a_row_itemized_by_hand_is_no_new_transfer(tmp_path):
    rows = (("bofa_checking", "2026-12-14", -800.0, AMEX_PAYMENT), WIRE_OUT, WIRE_IN)
    connection = database(tmp_path, *rows)
    splits = {"r0": [{"line": 1, "category": "travel", "amount": -800.0, "memo": "", "file_line": 2}],
              "r1": [{"line": 1, "category": "housing", "amount": -4000.0, "memo": "", "file_line": 3}],
              "r2": [{"line": 1, "category": "income", "amount": 4000.0, "memo": "", "file_line": 4}]}
    categorize.categorize(connection, NO_RULES, splits)
    assert results(connection) == {"r0": ("uncategorized", None), "r1": ("uncategorized", None), "r2": (UNSORTED, None)}
    assert queries.income_and_spending(tmp_path / "finance.db").loc["2026-12"].tolist() == [4000.0, 4800.0]


def test_a_row_with_a_typed_receipt_is_no_new_transfer():
    with db.connect() as connection:
        connection.executemany("INSERT INTO transactions (id, account, date, amount, description, month, imported_at)"
                               " VALUES (?, ?, ?, ?, ?, '2026-12', 'test')", [("out", *WIRE_OUT)])
    actions.rerun_rules()
    actions.save_typed_receipt("out", [{"name": "PIANO", "amount": "4000.00", "category": "hobbies"}])
    with db.connect() as connection:
        connection.execute("INSERT INTO transactions (id, account, date, amount, description, month, imported_at)"
                           " VALUES ('in', ?, ?, ?, ?, '2026-12', 'test')", WIRE_IN)
    actions.rerun_rules()
    assert queries.receipt("out")["kind"] == "typed" and queries.transaction("out")["category"] == "uncategorized"


def test_the_report_lists_unsorted_deposits_and_says_how_many(tmp_path):
    connection = database(tmp_path, WIRE_IN, WIRE_OUT[:3] + ("ACME MOVERS",))
    categorize.categorize(connection, NO_RULES)
    assert {group["merchant"]: (group["count"], group["unsorted"]) for group in categorize.uncategorized_report(connection)} == {
        categorize.merchant_key(WIRE_IN[3]): (1, 1), "ACME MOVERS": (1, 0)}


ONLINE = "ONLINE TRANSFER,transfer,contains\n"


@pytest.mark.parametrize(("rows", "spending"), [
    ((("bofa_checking", "2026-12-15", 500.0, "ONLINE TRANSFER FROM SAV"), ("amex", "2026-12-12", -500.0, "DELTA AIR LINES")), 500.0),
    ((("bofa_checking", "2026-12-15", 500.0, "ONLINE TRANSFER FROM SAV"),
      ("fidelity_cash", "2026-12-12", -500.0, "COMED ELECTRIC BILL")), 500.0),
    ((("bofa_checking", "2026-12-15", -200.0, "ONLINE TRANSFER TO SAV"), ("amex", "2026-12-16", 200.0, "BEST BUY"),
      ("amex", "2026-12-03", -900.0, "BEST BUY")), 700.0),
    ((("bofa_checking", "2026-12-15", -2000.0, "ONLINE TRANSFER TO SAV"),
      ("fidelity_cash", "2026-12-16", 2000.0, "ACME CORP PAYROLL")), 0.0),
])
def test_a_transfer_rule_takes_no_purchase_bill_refund_or_pay_of_the_same_amount(tmp_path, rows, spending):
    found, spent = sorted_rows(tmp_path, rows, ONLINE)
    assert found["r0"] == ("transfer", None) and found["r1"][1] is None and spent == spending
    assert found["r1"][0] in ("uncategorized", UNSORTED)  # still listed


def test_a_card_purchase_that_says_transfer_is_no_move(tmp_path):
    rows = (("amex", "2026-12-12", -90.0, "AIRPORT TRANSFER TAXI"), ("bofa_checking", "2026-12-14", 90.0, "ACME CORP EFT EXPENSES"))
    found, spending = sorted_rows(tmp_path, rows)
    assert found == {"r0": ("uncategorized", None), "r1": (UNSORTED, None)} and spending == 90


@pytest.mark.parametrize(("text", "plain"), [
    ("Withdrawal", True), ("CASH WITHDRAWAL (Cash)", True), ("Online Deposit 0012", True), ("DEBIT", True),
    ("WITHDRAWAL ACME", False), ("CHECK 101", False), ("DEPOSITORY TRUST", False), ("123", False)])
def test_a_plain_row_says_nothing_but_that_money_went_in_or_out(text, plain):
    row = {"account": "fidelity_cash", "amount": -5.0, "description": text}
    assert (categorize.move_sign(row, "uncategorized") == "plain") is plain


def weekly_wires(missing: str) -> tuple:
    """Eight weekly wires of 500 from the bank to brokerage, each arriving 2 or 3 days later, without one arrival."""
    first = date(2026, 10, 5)
    out = [("bofa_checking", str(first + timedelta(weeks=week)), -500.0, "WIRE TYPE:WIRE OUT") for week in range(8)]
    into = [("fidelity_brokerage", str(first + timedelta(weeks=week, days=2 + week % 2)), 500.0, "WIRE RECEIVED (Cash)")
            for week in range(8)]
    del into[{"last": 7, "middle": 4}[missing]]
    return (*out, *into)


@pytest.mark.parametrize(("missing", "alone"), [("last", "r7"), ("middle", "r4")])
@pytest.mark.parametrize("rules", ["", "WIRE OUT,transfer,contains\n"])
def test_one_missing_side_leaves_the_other_equal_wires_linked(tmp_path, missing, alone, rules):
    found, _ = sorted_rows(tmp_path, (*weekly_wires(missing), ("amex", "2026-12-03", -20.0, "COSTCO")), rules)
    sent = [f"r{week}" for week in range(8)]
    unlinked = [key for key in sent if found[key][1] is None]
    assert len(unlinked) == 1 and (rules or unlinked == [alone])  # by a rule, 10 days: a wire may take the next one's arrival
    assert all(found[key][1] for key in (f"r{number}" for number in range(8, 15)))


def test_two_equal_wires_with_one_arrival_link_one(tmp_path):
    found, spending = sorted_rows(tmp_path, (WIRE_OUT, ("fidelity_cash", "2026-12-17", *WIRE_OUT[2:]), WIRE_IN))
    assert found == {"r0": ("transfer", "r2"), "r1": ("uncategorized", None), "r2": ("transfer", "r0")} and spending == 4000


CARD_PAID = (("fidelity_brokerage", "2026-12-20", -800.0, "DIRECT DEBIT AMEX EPAYMENT (Cash)"),
             ("amex", "2026-12-21", 800.0, "ONLINE PAYMENT - THANK YOU"), ("amex", "2026-12-03", -800.0, "COSTCO WHSE"))


def test_a_rule_links_a_card_payment_from_an_account_without_a_pair(tmp_path):
    found, spending = sorted_rows(tmp_path, CARD_PAID)
    assert found["r0"] == ("uncategorized", None) and found["r1"] == (UNSORTED, None) and spending == 1600
    (tmp_path / "ruled").mkdir()
    found, spending = sorted_rows(tmp_path / "ruled", CARD_PAID, "AMEX EPAYMENT,transfer,contains\n")
    assert found["r0"] == ("transfer", "r1") and found["r1"] == ("transfer", "r0") and spending == 800


# 4,000 from one account through the bank to another.
PASSED_ON = (WIRE_OUT, WIRE_IN, ("bofa_checking", "2026-12-16", -4000.0, "WIRE TYPE:WIRE OUT"),
             ("fidelity_hsa", "2026-12-17", 4000.0, "WIRE RECEIVED (Cash)"))


def test_equal_money_passed_on_through_an_account_links_both_moves(tmp_path):
    found, spending = sorted_rows(tmp_path, PASSED_ON)
    assert [partner for _, partner in found.values()] == ["r1", "r0", "r3", "r2"] and spending == 0


def test_equal_moves_between_more_accounts_stay_unpaired_when_they_can_match_two_ways(tmp_path):
    rows = (WIRE_OUT, WIRE_IN, ("fidelity_brokerage", *WIRE_OUT[1:]), ("fidelity_hsa", *WIRE_IN[1:3], "WIRE RECEIVED (Cash)"))
    found, _ = sorted_rows(tmp_path, rows)
    assert [partner for _, partner in found.values()] == [None] * 4


@pytest.mark.parametrize("name", ["unsorted", config.UNSORTED])
def test_unsorted_is_no_category_a_rule_can_name(tmp_path, name):
    with pytest.raises(categorize.RulesError, match="isn't a category"):
        rules_from(tmp_path, f"WIRE,{name},contains\n")
